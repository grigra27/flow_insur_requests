"""Предупреждение после изменения условий относится к действительным предложениям свода."""
from django.test import TestCase
from django.urls import reverse

from summaries.models import InsuranceOffer, InsuranceSummary, InsurerResponse

from .models import InsuranceRequest
from .test_attachment_equipment import RequestWorkflowMixin, example


class QuoteOfferReviewTests(RequestWorkflowMixin, TestCase):
    warning = 'Условия запроса изменились.'

    def setUp(self):
        super().setUp()
        self.source = InsuranceRequest.objects.create(**example(
            status='emails_sent', additional_data={'quote_offer_review_required': True},
        ))
        self.card = self.url('request_detail', self.source)

    def check_pages(self, summary, *, show):
        for url in (self.card, reverse('summaries:summary_detail', args=[summary.pk])):
            with self.subTest(url=url, show=show):
                self.assertContains(self.client.get(url), self.warning, count=int(show))

    def offer(self, summary, **kwargs):
        return InsuranceOffer.objects.create(
            summary=summary, company_name='Согаз', insurance_sum=200000,
            premium_with_franchise_1=10000, **kwargs,
        )

    def test_no_summary_keeps_resend_warning_separate(self):
        self.source.additional_data['quote_resend_required'] = True
        self.source.save()
        page = self.client.get(self.card)
        self.assertContains(page, 'id="quote-resend-warning"')
        self.assertNotContains(page, self.warning)

    def test_empty_summary_ignores_outdated_counter_and_preserves_flag(self):
        summary = InsuranceSummary.objects.create(request=self.source, total_offers=2)
        self.check_pages(summary, show=False)
        self.source.refresh_from_db()
        self.assertTrue(self.source.additional_data['quote_offer_review_required'])

    def test_invalid_offer_with_response_is_not_shown_for_review(self):
        summary = InsuranceSummary.objects.create(request=self.source)
        self.offer(summary, is_valid=False)
        self.assertTrue(InsurerResponse.objects.filter(summary=summary).exists())
        self.check_pages(summary, show=False)

    def test_last_valid_offer_removed_hides_warning_on_both_pages(self):
        summary = InsuranceSummary.objects.create(request=self.source)
        offer = self.offer(summary)
        self.check_pages(summary, show=True)
        offer.delete()
        self.check_pages(summary, show=False)

    def test_offer_without_terms_change_does_not_need_review(self):
        self.source.additional_data = {}
        self.source.save()
        summary = InsuranceSummary.objects.create(request=self.source)
        self.offer(summary)
        self.check_pages(summary, show=False)
