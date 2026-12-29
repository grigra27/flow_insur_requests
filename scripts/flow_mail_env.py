"""Build a private, validated Flow Mail environment for the Timeweb release."""
import os
import re
from pathlib import Path


SCOPES = ("RESOLVE", "UPLOAD", "PREPARE", "CONFIRM", "READ", "CANCEL", "CHECK")
POLIS_API = "https://polis.insflow.ru/internal/mail/v1"


def settings_for_release(env):
    def flag(key):
        value = env.get(key, "").strip().lower() or "false"
        if value not in ("true", "false", "1", "0"):
            raise ValueError("Invalid mail flag " + key)
        return value in ("true", "1")

    enabled = flag("FLOW_MAIL_ENABLED")
    send = flag("FLOW_MAIL_SEND_ENABLED")
    restricted = not env.get("FLOW_MAIL_OWNER_ONLY", "").strip() or flag("FLOW_MAIL_OWNER_ONLY")
    owner = env.get("FLOW_MAIL_OWNER_ID", "").strip() or "0"
    if not re.fullmatch(r"0|[1-9][0-9]{0,17}", owner) or (restricted and send and owner == "0"):
        raise ValueError("Missing or invalid sending account")
    if send and not enabled:
        raise ValueError("Sending requires Flow Mail")
    url = env.get("FLOW_MAIL_API_URL", "").rstrip("/")
    if url and url != POLIS_API:
        raise ValueError("Unexpected mail executor for the Timeweb release")
    result = {
        "FLOW_MAIL_ENABLED": str(enabled).lower(),
        "FLOW_MAIL_SEND_ENABLED": str(send).lower(),
        "FLOW_MAIL_OWNER_ONLY": str(restricted).lower(),
        "FLOW_MAIL_OWNER_ID": owner,
        "FLOW_MAIL_API_URL": url,
    }
    seen = {env.get("FLOW_SERVICE_TOKEN"), env.get("TIMEWEB_SECRET_KEY")}
    for scope in SCOPES:
        key = f"FLOW_MAIL_{scope}_TOKEN"
        value = env.get(key, "")
        if value:
            # One line, no dotenv substitutions and no overlap between scopes.
            if not re.fullmatch(r"[A-Za-z0-9._~-]{32,256}", value) or value in seen:
                raise ValueError("Invalid or reused mail key " + key)
            seen.add(value)
        elif enabled:
            raise ValueError("Missing mail key " + key)
        result[key] = value
    if enabled and not url:
        raise ValueError("Mail executor is not configured")
    return result


if __name__ == "__main__":
    try:
        config = settings_for_release(os.environ)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    # This file is created by the release job under umask 077. Never print it.
    path = Path("server_env/server.env")
    if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
        raise SystemExit("Private server.env required")
    with path.open("a", encoding="utf-8") as out:
        out.writelines(f"{name}={value}\n" for name, value in config.items())
