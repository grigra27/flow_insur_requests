from types import SimpleNamespace

from django.conf import settings
from django.db.models import Count, OuterRef, Q, Subquery
from insurance_requests.models import InsuranceRequest
from summaries.models import (
    InsuranceOffer,
    InsuranceSummary,
    InsurerResponse,
    SummaryCompanyStatus,
)
from summaries.response_sections import _equipment_assembly_needed

from flow_mcp.backend import first, money, page, wire_value
from flow_mcp.contract import MOSCOW, fingerprint, metric, pk, ref, reply, require

from .projection import AssemblyPresence

TYPES = {
    "КАСКО": "casco",
    "страхование спецтехники": "equipment",
    "страхование имущества": "property",
    "другое": "other",
}
REQUEST_FIELDS = (
    "pk",
    "summary__pk",
    "status",
    "created_at",
    "insurance_type",
    "deal_status",
    "item_no",
    "item_count",
    "source_object_count",
)
SUMMARY_FIELDS = (
    "pk",
    "request_id",
    "status",
    "created_at",
    "completed_at",
    "selected_company",
    "selected_franchise_variant",
    "request__created_at",
    "request__insurance_type",
    "request__status",
    "request__source_object_count",
    "updated_at",
)
EXTRAS = {
    "inspection": "inspection_status",
    "rnpk": "rnpk_status",
    "osvr": "osvr_status",
    "ce": "ce_risks_status",
    "smr": "smr_status",
    "smr_cost": "smr_cost",
    "transport_cost": "transport_cost",
    "equipment_assembly": "equipment_assembly_status",
    "assembly_rate_pct": "equipment_assembly_rate",
    "assembly_cost": "equipment_assembly_cost",
}


def day(v):
    return v.astimezone(MOSCOW).date().isoformat()


def required_years(request_id, fixture):
    # Historical fixture assertions have no authority over a Lite observation.
    if settings.AGENT_READ_MODE == "lite":
        return None
    return fixture["years"].get(str(request_id))


def request_row(r, fixture):
    return dict(
        request_ref=ref("zs:request", r["pk"]),
        summary_ref=ref("zs:summary", r["summary__pk"]) if r["summary__pk"] else None,
        status=r["status"],
        created_date=day(r["created_at"]),
        insurance_type=fixture.get("request_types", TYPES).get(r["insurance_type"], "unknown"),
        required_years=required_years(r["pk"], fixture),
        deal_status=r["deal_status"] or None,
        **{k: r[k] for k in ("item_no", "item_count", "source_object_count")},
    )


def extras(row):
    result = {k: None for k in (*EXTRAS, "basis_present", "terms_present")}
    if row:
        for key, col in EXTRAS.items():
            val = row[col]
            if key in ("smr_cost", "transport_cost", "assembly_cost"):
                val = money(val)
            elif key == "assembly_rate_pct" and val is not None:
                val = str(val)
            elif key == "osvr":
                val = {"none": "declined", "limited": "other"}.get(val, val)
            result[key] = val if val != "" else None
        result.update(basis_present=row["basis"], terms_present=row["terms"])
    return result


def offer_page(qs, responses, codes, limit, after, currency):
    if after:
        require(len(after) == 2 and all(type(x) is int for x in after))
        qs = qs.filter(pk__gte=after[0])
    fields = ["pk", "company_name", "insurance_year", "insurance_sum"]
    for v in (1, 2):
        fields.extend(
            [
                f"premium_with_franchise_{v}",
                f"franchise_{v}",
                f"payments_per_year_variant_{v}",
                f"installment_variant_{v}",
            ]
        )
    rows = list(qs.order_by("pk").values(*fields)[: limit + 2])
    presence = AssemblyPresence.objects.using(responses.db).filter(pk=OuterRef("pk"))
    by_company = {
        r["company_name"]: r
        for r in responses.filter(company_name__in={r["company_name"] for r in rows})
        .annotate(
            basis=Subquery(presence.values("basis_present")[:1]),
            terms=Subquery(presence.values("terms_present")[:1]),
        )
        .values("company_name", "basis", "terms", *EXTRAS.values())
    }
    result = []
    keys = []
    for r in rows:
        for v in (1, 2):
            key = [r["pk"], v]
            if after and key <= after:
                continue
            premium = r[f"premium_with_franchise_{v}"]
            if v == 2 and premium is None and r["franchise_2"] is None:
                continue
            result.append(
                dict(
                    company_code=codes[r["company_name"]],
                    year=r["insurance_year"],
                    variant=v,
                    premium=money(premium),
                    insurance_sum=money(r["insurance_sum"]),
                    franchise=money(r[f"franchise_{v}"]),
                    installments=r[f"payments_per_year_variant_{v}"]
                    if r[f"installment_variant_{v}"]
                    else 1,
                    currency=currency,
                    extras=extras(by_company.get(r["company_name"])),
                )
            )
            keys.append(key)
            if len(result) > limit:
                return result[:limit], keys[limit - 1]
    return result, None


def summary(alias, op, qs, args, after, fixture):
    sid = pk(args["summary_ref"], "zs:summary")
    scoped = qs.filter(pk=sid)
    codes = fixture["companies"]
    # Map selected_company in SQL. Unknown free text never enters the read service.
    from django.db.models import Case, CharField, Value, When

    scoped = scoped.annotate(
        selected_code=Case(
            *[When(selected_company=k, then=Value(v)) for k, v in codes.items()],
            default=Value(None),
            output_field=CharField(),
        )
    )
    lite_link_context = (
        settings.AGENT_READ_MODE == "lite" and op == "read_summary_link_context"
    )
    kind_fields = (
        ("request__is_pledged_property", "request__is_seized_property")
        if lite_link_context
        else ()
    )
    s = first(
        scoped,
        *[k for k in SUMMARY_FIELDS if k != "selected_company"],
        "selected_code",
        *kind_fields,
    )
    selected = next((k for k, v in codes.items() if v == s["selected_code"]), None)
    all_offers = InsuranceOffer.objects.using(alias).filter(summary__in=scoped, is_valid=True)
    offers = all_offers.filter(company_name__in=codes, insurance_year__range=(1, 10))
    responses = InsurerResponse.objects.using(alias).filter(summary__in=scoped, company_name__in=codes)
    if op == "read_summary_link_context":
        # Hash only the bounded observation available to this read role. A change
        # outside the allowlisted projection cannot establish handoff equality.
        observed_offers, overflow = offer_page(offers, responses, codes, 100, None, fixture.get("currency"))
        warnings = ["SOURCE_EVIDENCE_INCOMPLETE"] if overflow is not None else []
        observation = fingerprint([
            {key: wire_value(value) for key, value in s.items()},
            observed_offers,
        ])
        assembly_verified = (
            not lite_link_context and fixture["assembly_handoff_verified"]
        )
        registration = (
            {"ordinary_registration": not any(s[field] for field in kind_fields)}
            if lite_link_context
            else {}
        )
        return reply(
            dict(
                **registration,
                total=s["request__source_object_count"],
                sent=s["request__status"] == "emails_sent" or s["status"] == "sent",
                assembly=_equipment_assembly_needed(
                    SimpleNamespace(
                        created_at=s["request__created_at"],
                        insurance_type=s["request__insurance_type"],
                    )
                )
                if assembly_verified
                else None,
                variant_risk=responses.filter(osvr_status="variant_2").exists()
                or offers.order_by()
                .values("company_name")
                .annotate(
                    first_values=Count("franchise_1", distinct=True),
                    second_values=Count("franchise_2", distinct=True),
                )
                .filter(Q(first_values__gt=1) | Q(second_values__gt=1))
                .exists(),
                handoff_revision=None,
                observation_revision=observation,
            ),
            warnings=warnings + ([] if assembly_verified else ["CONTRACT_UNVERIFIED"]),
        )
    statuses = SummaryCompanyStatus.objects.using(alias).filter(summary__in=scoped)
    records = list(
        statuses.filter(company__name__in=codes)
        .order_by("company_id")
        .values("company__name", "status")[:51]
    )
    complete = len(records) <= 50 and not statuses.exclude(company__name__in=codes).exists()
    complete = (
        complete and not all_offers.exclude(company_name__in=statuses.values("company__name")).exists()
    )
    companies = [
        dict(
            company_code=codes[r["company__name"]],
            status=r["status"],
            selected=selected == r["company__name"],
        )
        for r in records[:50]
    ]
    v = s["selected_franchise_variant"]
    years = (
        sorted(
            set(
                offers.filter(company_name=selected, **{f"premium_with_franchise_{v}__gt": 0})
                .values_list("insurance_year", flat=True)
                .distinct()
                .order_by()
            )
        )
        if selected and v in (1, 2)
        else None
    )
    required = required_years(s["request_id"], fixture)
    coverage = (
        "unknown"
        if not required or years is None
        else "complete"
        if set(required) <= set(years)
        else "incomplete"
    )
    records, key = offer_page(
        offers, responses, codes, args.get("limit", 20), after, fixture.get("currency")
    )
    warnings = []
    if coverage != "complete":
        warnings.append("REQUIRED_YEARS_UNKNOWN" if coverage == "unknown" else "REQUIRED_YEARS_MISSING")
    if not complete:
        warnings.append("COMPANIES_INCOMPLETE")
    if all_offers.exclude(company_name__in=codes, insurance_year__range=(1, 10)).exists():
        warnings.append("OFFER_METADATA_INCOMPLETE")
    selected_rows = all_offers.filter(company_name=selected)
    variants = []
    if selected and selected_rows.exists():
        for variant in (1, 2):
            field = f"premium_with_franchise_{variant}"
            if not selected_rows.filter(
                Q(**{field + "__isnull": True}) | Q(**{field + "__lte": 0})
            ).exists():
                variants.append(variant)
    return reply(
        dict(
            summary_ref=args["summary_ref"],
            request_ref=ref("zs:request", s["request_id"]),
            status=s["status"],
            created_date=day(s["created_at"]),
            completed_at=wire_value(s["completed_at"]),
            selected_company_code=s["selected_code"],
            selected_variant=v,
            available_variants=variants,
            required_years=required,
            selected_offer_years=years,
            companies=companies,
            offers=records,
            company_metadata_complete=complete,
            year_coverage=coverage,
            status_is_delivery_evidence=False,
        ),
        key,
        warnings,
    )


def query(alias, op, body, branches, grant, fixture):
    args, after = body["args"], body["after"]
    requests = InsuranceRequest.objects.using(alias).filter(branch__in=branches)
    summaries = InsuranceSummary.objects.using(alias).filter(request__in=requests)
    if op in ("read_summary_link_context", "get_summary"):
        return summary(alias, op, summaries, args, after, fixture)
    if op == "get_request":
        return reply(
            request_row(
                first(requests.filter(pk=pk(args["request_ref"], "zs:request")), *REQUEST_FIELDS),
                fixture,
            )
        )
    bounds = (args["from"], args["to"])
    requests = requests.filter(created_at__date__range=bounds)
    if op == "get_metric":
        if args["metric_id"] == "M-Z03":
            qs = summaries.filter(
                created_at__date__range=bounds,
                status="completed_accepted",
                selected_company__isnull=False,
            ).exclude(selected_company="")
        else:
            require(args["metric_id"] == "M-Z01", "forbidden")
            qs = requests
        return metric(args, qs.count())
    if args.get("status"):
        requests = requests.filter(status=args["status"])
    rows, key = page(requests, REQUEST_FIELDS, ("created_at", "pk"), args.get("limit", 20), after)
    return reply([request_row(r, fixture) for r in rows], key)
