"""Tipalti Payer SOAP API: the only API that returns a bill's invoice file."""

import hashlib
import hmac
import random
from time import sleep, time
from xml.etree import ElementTree
from xml.sax.saxutils import escape

import requests

NS = "http://Tipalti.org/"
ATTEMPTS = 5


def _post(url, payer_name, api_key, ref_code):
    timestamp = str(int(time()))
    # Tipalti signs this call with the payer name and timestamp only, not the ref code.
    key = hmac.new(api_key.encode(), (payer_name + timestamp).encode(), hashlib.sha256).hexdigest()
    body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<soap12:Envelope xmlns:soap12="http://www.w3.org/2003/05/soap-envelope">'
        f'<soap12:Body><GetPayeeInvoiceFile xmlns="{NS}">'
        f"<payerName>{escape(payer_name)}</payerName><timestamp>{timestamp}</timestamp>"
        f"<key>{key}</key><invoiceRefCode>{escape(ref_code)}</invoiceRefCode>"
        "</GetPayeeInvoiceFile></soap12:Body></soap12:Envelope>"
    )
    return requests.post(
        url,
        data=body.encode(),
        headers={"Content-Type": "application/soap+xml; charset=utf-8"},
        timeout=(10, 120),
    )


def get_payee_invoice_file(url, payer_name, api_key, ref_code):
    """Return the GetPayeeInvoiceFile result, or None when the bill has no file."""
    for attempt in range(ATTEMPTS):
        # Each attempt signs a fresh timestamp, so a retry never reuses an expired key.
        try:
            response = _post(url, payer_name, api_key, ref_code)
        except (requests.ConnectionError, requests.Timeout):
            if attempt == ATTEMPTS - 1:
                raise
            sleep(random.uniform(0, 2 ** (attempt + 1)))
            continue
        if response.status_code == 429 or response.status_code >= 500:
            if attempt == ATTEMPTS - 1:
                response.raise_for_status()
            retry_after = response.headers.get("Retry-After", "")
            if retry_after.isdigit():
                sleep(int(retry_after))
            else:
                sleep(random.uniform(0, 2 ** (attempt + 1)))
            continue
        break
    response.raise_for_status()
    result = ElementTree.fromstring(response.content).find(f".//{{{NS}}}GetPayeeInvoiceFileResult")
    if result is None:
        raise ValueError("Tipalti SOAP response has no GetPayeeInvoiceFileResult")
    fields = {child.tag.removeprefix(f"{{{NS}}}"): child.text for child in result}
    code = fields.get("errorCode")
    if code == "InvoiceFileNotFound":
        return None
    if code != "OK":
        raise ValueError(f"Tipalti GetPayeeInvoiceFile failed: {code}")
    return {
        "file_name": fields.get("FileName"),
        "file_size": int(fields.get("FileSize") or 0),
        "content": fields.get("File") or "",
    }
