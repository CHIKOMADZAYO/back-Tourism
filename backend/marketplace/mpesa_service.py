import base64
import logging
import re
import time
from datetime import datetime
from urllib.parse import urlparse
from zoneinfo import ZoneInfo
import requests
from django.conf import settings

logger = logging.getLogger(__name__)

_token_cache: dict[str, object] = {"token": "", "expires_at": 0.0}

ALLOWED_SAFARICOM_HOSTS = {"sandbox.safaricom.co.ke", "api.safaricom.co.ke"}


def format_kenyan_phone(phone: str) -> str:
    """
    Normalizes Kenyan phone numbers into Safaricom Daraja MSISDN format: 2547XXXXXXXX / 2541XXXXXXXX.
    """
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("0") and len(digits) == 10:
        digits = "254" + digits[1:]
    elif digits.startswith("7") or digits.startswith("1"):
        if len(digits) == 9:
            digits = "254" + digits
    if not (digits.startswith("254") and len(digits) == 12):
        raise ValueError(
            "Invalid Kenyan phone number. Expected format like +254712345678 or 0712345678."
        )
    return digits


def nairobi_timestamp() -> str:
    return datetime.now(ZoneInfo("Africa/Nairobi")).strftime("%Y%m%d%H%M%S")


def generate_daraja_password(short_code: str, passkey: str, timestamp: str) -> str:
    raw = f"{short_code}{passkey}{timestamp}".encode("utf-8")
    return base64.b64encode(raw).decode("utf-8")


def daraja_is_configured() -> bool:
    return bool(
        getattr(settings, "MPESA_CONSUMER_KEY", "")
        and getattr(settings, "MPESA_CONSUMER_SECRET", "")
        and getattr(settings, "MPESA_PASSKEY", "")
        and getattr(settings, "MPESA_SHORT_CODE", "")
    )


def _daraja_urls() -> tuple[str, str, str]:
    env = (getattr(settings, "MPESA_ENV", "sandbox") or "sandbox").lower()
    base = "https://api.safaricom.co.ke" if env == "production" else "https://sandbox.safaricom.co.ke"
    return (
        f"{base}/oauth/v1/generate?grant_type=client_credentials",
        f"{base}/mpesa/stkpush/v1/processrequest",
        f"{base}/mpesa/stkpushquery/v1/query",
    )


def get_daraja_access_token() -> str:
    now = time.monotonic()
    if _token_cache["token"] and now < float(_token_cache["expires_at"]):
        return str(_token_cache["token"])

    consumer_key = getattr(settings, "MPESA_CONSUMER_KEY", "")
    consumer_secret = getattr(settings, "MPESA_CONSUMER_SECRET", "")
    if not consumer_key or not consumer_secret:
        raise RuntimeError("MPESA_CONSUMER_KEY and MPESA_CONSUMER_SECRET are not configured.")

    oauth_url, _, _ = _daraja_urls()
    resp = requests.get(
        oauth_url,
        auth=(consumer_key, consumer_secret),
        timeout=15,
    )
    resp.raise_for_status()
    data = resp.json()
    token = data.get("access_token")
    if not token:
        raise RuntimeError(f"Safaricom OAuth did not return access_token: {data}")

    expires_in = int(data.get("expires_in", 3599))
    _token_cache["token"] = token
    _token_cache["expires_at"] = now + max(60, expires_in - 60)
    return token


def resolve_callback_url(request=None) -> str:
    configured = (getattr(settings, "MPESA_CALLBACK_URL", "") or "").strip()
    app_url = (getattr(settings, "APP_URL_CLEAN", "") or "").strip()
    if configured:
        callback_url = configured
    elif app_url:
        callback_url = f"{app_url.rstrip('/')}/api/mpesa/callback/"
    elif request is not None:
        callback_url = request.build_absolute_uri("/api/mpesa/callback/")
    else:
        raise ValueError("Set MPESA_CALLBACK_URL to a publicly reachable HTTPS callback URL.")

    parsed = urlparse(callback_url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("MPESA_CALLBACK_URL must use HTTPS and a public hostname. For local development, use an HTTPS tunnel such as ngrok.")
    if parsed.hostname in {"localhost", "127.0.0.1", "sandbox.safaricom.co.ke", "api.safaricom.co.ke"}:
        raise ValueError("MPESA_CALLBACK_URL must point to this app's public server, not localhost or a Safaricom API URL.")
    if parsed.path.rstrip("/") != "/api/mpesa/callback":
        raise ValueError("MPESA_CALLBACK_URL must end with /api/mpesa/callback/.")
    return callback_url.rstrip("/") + "/"


def initiate_daraja_stk_push(
    *,
    phone_number: str,
    amount_kes: float,
    account_reference: str,
    transaction_desc: str,
    callback_url: str,
) -> dict:
    short_code = getattr(settings, "MPESA_SHORT_CODE", "174379")
    passkey = getattr(settings, "MPESA_PASSKEY", "")
    if not passkey:
        raise RuntimeError("MPESA_PASSKEY is not configured.")

    msisdn = format_kenyan_phone(phone_number)
    timestamp = nairobi_timestamp()
    password = generate_daraja_password(short_code, passkey, timestamp)
    token = get_daraja_access_token()
    _, stk_url, _ = _daraja_urls()

    payload = {
        "BusinessShortCode": short_code,
        "Password": password,
        "Timestamp": timestamp,
        "TransactionType": "CustomerPayBillOnline",
        "Amount": max(1, int(round(float(amount_kes)))),
        "PartyA": msisdn,
        "PartyB": short_code,
        "PhoneNumber": msisdn,
        "CallBackURL": callback_url,
        "AccountReference": account_reference[:12],
        "TransactionDesc": transaction_desc[:13],
    }

    resp = requests.post(
        stk_url,
        json=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        timeout=20,
    )
    data = resp.json()
    if not resp.ok or str(data.get("ResponseCode", "")) != "0":
        raise RuntimeError(
            data.get("errorMessage")
            or data.get("ResponseDescription")
            or f"Safaricom STK Push failed (HTTP {resp.status_code})"
        )
    return data


def query_daraja_stk_status(checkout_request_id: str) -> dict:
    short_code = getattr(settings, "MPESA_SHORT_CODE", "174379")
    passkey = getattr(settings, "MPESA_PASSKEY", "")
    if not passkey:
        raise RuntimeError("MPESA_PASSKEY is not configured.")

    timestamp = nairobi_timestamp()
    password = generate_daraja_password(short_code, passkey, timestamp)
    token = get_daraja_access_token()
    _, _, query_url = _daraja_urls()

    payload = {
        "BusinessShortCode": short_code,
        "Password": password,
        "Timestamp": timestamp,
        "CheckoutRequestID": checkout_request_id,
    }
    resp = requests.post(
        query_url,
        json=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        timeout=15,
    )
    return resp.json()
