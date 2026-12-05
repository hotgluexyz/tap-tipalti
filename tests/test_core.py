"""Tests standard tap features using the built-in SDK tests library."""

import hashlib
import hmac
import json
import logging
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import Mock

import jsonschema
import pytest
import responses
from hotglue_singer_sdk.exceptions import FatalAPIError, RetriableAPIError
from hotglue_singer_sdk.testing import get_standard_tap_tests

from tap_tipalti.tap import TapTipalti

SAMPLE_CONFIG = {
    "client_id": "placeholder",
    "client_secret": "placeholder",
    "_refresh_token_via_hg_api": False,
}

# _test_stream_connections makes live HTTP calls; excluded by default.
# Replace SAMPLE_CONFIG placeholders with real credentials and call it directly.
_STANDARD_TESTS = [
    t
    for t in get_standard_tap_tests(TapTipalti, config=SAMPLE_CONFIG)
    if getattr(t, "__name__", "") != "_test_stream_connections"
]


@pytest.mark.parametrize("test_func", _STANDARD_TESTS)
def test_standard(test_func):
    """Run built-in SDK tap tests (CLI output and catalog discovery)."""
    test_func()


def test_catalog_schemas_and_stream_keys():
    tap = TapTipalti(config=SAMPLE_CONFIG)
    assert set(tap.streams) == {
        "payees",
        "invoices",
        "invoice_lines",
        "gl_accounts",
        "payment_terms",
        "payments",
        "payer_entities",
        "custom_fields",
        "custom_field_value_options",
        "tax_codes",
        "invoice_attachments",
    }
    for stream in tap.catalog_dict["streams"]:
        jsonschema.Draft7Validator.check_schema(stream["schema"])
        expected_keys = {
            "invoice_lines": ["invoice_id", "id"],
            "custom_field_value_options": ["custom_field_id", "id"],
            "invoice_attachments": ["invoice_id"],
        }.get(stream["stream"], ["id"])
        assert stream["key_properties"] == expected_keys


@responses.activate
def test_paginated_invoices_preserve_null_dates_and_coded_decimal_lines(capsys, caplog):
    """The emitted Singer contract must retain legacy bills and their coding."""
    caplog.set_level(logging.INFO)
    tap = TapTipalti(config=SAMPLE_CONFIG)
    catalog = tap.catalog_dict
    for stream in catalog["streams"]:
        for metadata in stream["metadata"]:
            if not metadata["breadcrumb"]:
                metadata["metadata"]["selected"] = stream["stream"] in ("invoices", "invoice_lines")
    tap = TapTipalti(config=SAMPLE_CONFIG, catalog=catalog)
    responses.post(
        SAMPLE_CONFIG.get("token_url", "https://sso.sandbox.tipalti.com/connect/token"),
        json={"access_token": "test-token", "expires_in": 3600},
    )
    line = {
        "id": "line-1",
        "quantity": 1.5,
        "unitPrice": 17.25,
        "netAmount": 25.875,
        "expenseAccountId": "gl-42",
        "taxCodeId": None,
        "description": "Consulting",
        "customFieldValues": [
            {"customFieldId": "department", "valueType": "LIST", "valuesIds": ["engineering"]}
        ],
    }
    responses.get(
        "https://api-sb.tipalti.com/api/v1/invoices",
        match=[responses.matchers.query_param_matcher({"page-size": "100"})],
        json={
            "pageInfo": {"hasNextPage": True, "nextPageCursor": "opaque+/="},
            "items": [{"id": "invoice-1", "updatedDate": None, "links": None, "lines": [line]}],
        },
    )
    responses.get(
        "https://api-sb.tipalti.com/api/v1/invoices",
        match=[
            responses.matchers.query_param_matcher({"page-size": "100", "page-cursor": "opaque+/="})
        ],
        json={
            "pageInfo": {"hasNextPage": False, "nextPageCursor": "unused"},
            "items": [{"id": "invoice-2", "updatedDate": "2026-12-01T00:00:00Z", "lines": []}],
        },
    )
    tap.sync_all()
    messages = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    records = [m for m in messages if m["type"] == "RECORD"]
    invoices = [m["record"] for m in records if m["stream"] == "invoices"]
    assert [r["id"] for r in invoices] == ["invoice-1", "invoice-2"]
    assert invoices[0]["updatedDate"] is None
    assert invoices[0]["links"] is None
    assert [m["record"] for m in records if m["stream"] == "invoice_lines"] == [
        {**line, "invoice_id": "invoice-1"}
    ]
    states = [m["value"] for m in messages if m["type"] == "STATE"]
    assert states
    assert "invoice-1" not in json.dumps(states)
    assert "Beginning full_table sync of 'invoice_lines'" in caplog.text
    assert "record_count" in caplog.text
    for sensitive in ("Consulting", "25.875", "engineering"):
        assert sensitive not in caplog.text


@responses.activate
def test_token_transport_timeout_and_persisted_expiry(tmp_path):
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(SAMPLE_CONFIG))
    tap = TapTipalti(config=config_file)
    responses.post(
        "https://sso.sandbox.tipalti.com/connect/token",
        match=[responses.matchers.request_kwargs_matcher({"timeout": (10, 60)})],
        json={"access_token": "test-token", "expires_in": 3600},
    )
    before = datetime.now(timezone.utc).timestamp()
    assert tap.authenticator.auth_headers["Authorization"] == "Bearer test-token"
    after = datetime.now(timezone.utc).timestamp()
    persisted = json.loads(config_file.read_text())
    assert persisted["access_token"] == "test-token"
    assert int(before) + 3600 <= persisted["expires_in"] <= int(after) + 3600
    assert tap.authenticator.is_token_valid()


@pytest.mark.parametrize("status,expected_attempts", [(429, 5), (403, 1)])
@pytest.mark.parametrize("header", ["7", "invalid", "http-date", "asctime"])
@responses.activate
def test_retry_limit_and_retry_after(status, expected_attempts, header, monkeypatch):
    waits = []
    monkeypatch.setattr("tap_tipalti.client.time.sleep", waits.append)
    monkeypatch.setattr("tap_tipalti.client.random.uniform", lambda a, b: 0.25)
    if header in ("http-date", "asctime"):
        now = datetime(2026, 12, 3, 12, 0, 0, 500000, tzinfo=timezone.utc)
        clock = Mock(wraps=datetime)
        clock.now.return_value = now
        monkeypatch.setattr("tap_tipalti.client.datetime", clock)
        future = now + timedelta(seconds=30)
        header = (
            format_datetime(future, usegmt=True)
            if header == "http-date"
            else future.strftime("%a %b %d %H:%M:%S %Y")
        )
    responses.post(
        "https://sso.sandbox.tipalti.com/connect/token",
        json={"access_token": "test-token", "expires_in": 3600},
    )
    responses.get(
        "https://api-sb.tipalti.com/api/v1/payees", status=status, headers={"Retry-After": header}
    )
    tap = TapTipalti(config=SAMPLE_CONFIG)
    with pytest.raises(RetriableAPIError if status == 429 else FatalAPIError):
        list(tap.streams["payees"].get_records(None))
    assert len(responses.calls) - 1 == expected_attempts
    if header in ("7", "invalid"):
        assert waits == [7.0 if header == "7" else 0.25] * (expected_attempts - 1)
    else:
        assert waits == [29.5] * (expected_attempts - 1)


@pytest.mark.parametrize("select_fields", [True, False])
@responses.activate
def test_payments_and_metadata_preserve_relationships_and_options(select_fields, capsys):
    """Options retain their parent even when only the child stream is selected."""
    tap = TapTipalti(config=SAMPLE_CONFIG)
    catalog = tap.catalog_dict
    selected = {"payments", "payer_entities", "custom_field_value_options", "tax_codes"}
    if select_fields:
        selected.add("custom_fields")
    for stream in catalog["streams"]:
        for metadata in stream["metadata"]:
            if not metadata["breadcrumb"]:
                metadata["metadata"]["selected"] = stream["stream"] in selected
    tap = TapTipalti(config=SAMPLE_CONFIG, catalog=catalog)
    responses.post(
        "https://sso.sandbox.tipalti.com/connect/token",
        json={"access_token": "test-token", "expires_in": 3600},
    )
    payments = [
        {
            "id": "payment-1",
            "payeeId": "vendor-7",
            "payerEntityId": "entity-2",
            "status": "PAID",
            "paymentMethod": "ACH",
            "detailedStatus": None,
            "transactionCompletionDate": "2026-12-02T13:02:00Z",
            "amountSubmitted": {"amount": 125.75, "currency": "USD"},
            "payeePaidAmount": {"amount": 124.5, "currency": "USD"},
            "fees": [
                {
                    "type": "TRANSACTION",
                    "entityType": "PAYEE",
                    "amount": {"amount": 1.25, "currency": "USD"},
                }
            ],
            "exchangeRates": None,
            "tax": None,
            "customFieldValues": None,
        },
        {
            "id": "payment-2",
            "status": "REJECTED",
            "paymentMethod": "CHECK",
            "transactionCompletionDate": None,
            "fees": [],
        },
    ]
    fields = [
        {
            "id": "department",
            "valueType": "LIST",
            "name": "Department",
            "isActive": True,
            "resources": ["INVOICE"],
            "attributes": None,
        },
        {"id": "note", "valueType": "TEXT", "name": "Note", "isActive": True},
        {"id": "location", "valueType": "LIST", "name": "Location", "isActive": False},
    ]
    entity = {
        "id": "entity-2",
        "entityName": "US",
        "legalName": None,
        "isDefault": False,
        "incomeTypes": ["OtherIncome"],
    }
    tax = {
        "id": "tax-1",
        "name": "Sales tax",
        "rate": 8.25,
        "isActive": False,
        "payerEntityIds": ["entity-2"],
    }
    base = "https://api-sb.tipalti.com/api/v1"
    for endpoint, records in (
        ("custom-fields", fields),
        ("payer-entities", [entity]),
        ("tax-codes", [tax]),
    ):
        responses.get(
            base + "/" + endpoint, json={"items": records, "pageInfo": {"hasNextPage": False}}
        )
    for index, payment in enumerate(payments):
        params = {"page-size": "100"}
        if index:
            params["page-cursor"] = "payments-next"
        responses.get(
            base + "/payments",
            match=[responses.matchers.query_param_matcher(params)],
            json={
                "items": [payment],
                "pageInfo": {
                    "hasNextPage": not index,
                    "nextPageCursor": "payments-next" if not index else None,
                },
            },
        )
    options = [
        (
            "department",
            {
                "id": "shared",
                "value": "Engineering",
                "isActive": True,
                "payerEntityIds": ["entity-2"],
            },
        ),
        (
            "department",
            {"id": "archived", "value": "Retired", "isActive": False, "payerEntityIds": []},
        ),
        (
            "location",
            {"id": "shared", "value": "New York", "isActive": False, "payerEntityIds": []},
        ),
    ]
    for index, (parent, option) in enumerate(options):
        params = {"page-size": "100"}
        if index == 1:
            params["page-cursor"] = "options-next"
        responses.get(
            base + f"/custom-fields/{parent}/value-options",
            match=[responses.matchers.query_param_matcher(params)],
            json={
                "items": [option],
                "pageInfo": {
                    "hasNextPage": index == 0,
                    "nextPageCursor": "options-next" if index == 0 else None,
                },
            },
        )
    tap.sync_all()
    messages = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    records = {}
    for message in messages:
        if message["type"] == "RECORD":
            record = message["record"]
            jsonschema.validate(record, tap.streams[message["stream"]].schema)
            records.setdefault(message["stream"], []).append(record)
    assert records["payments"] == payments
    assert records["payer_entities"] == [entity]
    assert records["tax_codes"] == [tax]
    assert records.get("custom_fields", []) == (fields if select_fields else [])
    assert records["custom_field_value_options"] == [
        {**option, "custom_field_id": parent} for parent, option in options
    ]
    assert "department" not in json.dumps([m for m in messages if m["type"] == "STATE"])


def soap_file_result(code, file_name=None, content=None):
    file = f"<FileName>{file_name}</FileName><FileSize>3</FileSize><File>{content}</File>"
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope"><soap:Body>'
        '<GetPayeeInvoiceFileResponse xmlns="http://Tipalti.org/"><GetPayeeInvoiceFileResult>'
        f"<errorMessage>{code}</errorMessage><errorCode>{code}</errorCode>"
        f"{file if content else '<FileSize>0</FileSize>'}"
        "</GetPayeeInvoiceFileResult></GetPayeeInvoiceFileResponse></soap:Body></soap:Envelope>"
    )


@responses.activate
def test_invoice_attachments_read_files_from_soap(capsys, monkeypatch):
    """Bills with a file emit it once; bills without a file or ref code emit nothing."""
    monkeypatch.setattr("tap_tipalti.soap.time", lambda: 1764850000.7)
    config = {**SAMPLE_CONFIG, "payer_name": "Payer & Co", "soap_api_key": "soap-secret"}
    tap = TapTipalti(config=config)
    catalog = tap.catalog_dict
    for stream in catalog["streams"]:
        for metadata in stream["metadata"]:
            if not metadata["breadcrumb"]:
                metadata["metadata"]["selected"] = stream["stream"] == "invoice_attachments"
    tap = TapTipalti(config=config, catalog=catalog)
    responses.post(
        "https://sso.sandbox.tipalti.com/connect/token",
        json={"access_token": "test-token", "expires_in": 3600},
    )
    responses.get(
        "https://api-sb.tipalti.com/api/v1/invoices",
        json={
            "pageInfo": {"hasNextPage": False},
            "items": [
                {"id": "invoice-1", "refCode": "ref-1", "lines": []},
                {"id": "invoice-2", "refCode": "ref-2", "lines": []},
                {"id": "invoice-3", "refCode": None, "lines": []},
            ],
        },
    )
    soap_url = "https://api.sandbox.tipalti.com/v14/PayerFunctions.asmx"
    responses.post(soap_url, body=soap_file_result("OK", "INV-10482.pdf", "JVBERg=="))
    responses.post(soap_url, body=soap_file_result("InvoiceFileNotFound"))
    tap.sync_all()
    messages = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert [m["record"] for m in messages if m["type"] == "RECORD"] == [
        {
            "invoice_id": "invoice-1",
            "ref_code": "ref-1",
            "file_name": "INV-10482.pdf",
            "file_size": 3,
            "content": "JVBERg==",
        }
    ]
    soap_calls = [c.request for c in responses.calls if c.request.url == soap_url]
    assert len(soap_calls) == 2
    expected_key = hmac.new(b"soap-secret", b"Payer & Co1764850000", hashlib.sha256).hexdigest()
    body = soap_calls[0].body
    assert isinstance(body, bytes)
    body = body.decode()
    assert "<payerName>Payer &amp; Co</payerName><timestamp>1764850000</timestamp>" in body
    assert f"<key>{expected_key}</key><invoiceRefCode>ref-1</invoiceRefCode>" in body


@responses.activate
def test_invoice_attachments_fail_on_soap_errors():
    responses.post("https://soap.test", body=soap_file_result("EncryptionKeyFailedValidation"))
    from tap_tipalti.soap import get_payee_invoice_file

    with pytest.raises(ValueError, match="EncryptionKeyFailedValidation"):
        get_payee_invoice_file("https://soap.test", "Payer", "key", "ref-1")


@responses.activate
def test_invoice_attachments_retry_transient_soap_failures_with_fresh_signatures(monkeypatch):
    from tap_tipalti.soap import get_payee_invoice_file

    clock = iter([1000.0, 1007.0])
    monkeypatch.setattr("tap_tipalti.soap.time", lambda: next(clock))
    sleeps = []
    monkeypatch.setattr("tap_tipalti.soap.sleep", sleeps.append)
    retry_at = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=30), usegmt=True)
    responses.post("https://soap.test", status=503, headers={"Retry-After": retry_at})
    responses.post("https://soap.test", body=soap_file_result("OK", "a.pdf", "JVBERg=="))

    assert get_payee_invoice_file("https://soap.test", "Payer", "key", "ref-1")["content"] == (
        "JVBERg=="
    )
    assert len(sleeps) == 1 and 25 < sleeps[0] <= 30
    bodies = [b for c in responses.calls if isinstance(b := c.request.body, bytes)]
    assert len(bodies) == 2
    keys = [
        hmac.new(b"key", f"Payer{t}".encode(), hashlib.sha256).hexdigest() for t in (1000, 1007)
    ]
    assert [f"<key>{k}</key>".encode() in b for k, b in zip(keys, bodies)] == [True, True]
