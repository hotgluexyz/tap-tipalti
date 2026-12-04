"""Tipalti resources. Schemas are resolved from Tipalti's published OpenAPI."""

import json
from pathlib import Path
from typing import ClassVar

from hotglue_singer_sdk import Stream

from tap_tipalti.client import TipaltiStream
from tap_tipalti.soap import get_payee_invoice_file

SCHEMAS = Path(__file__).parent / "schemas"


class InvoiceContext(dict):
    """Keep embedded lines out of SDK lifecycle and metric log representations."""

    def __repr__(self):
        return repr({"invoice_id": self["invoice_id"]})


class PayeesStream(TipaltiStream):
    name = "payees"
    path = "/payees"
    schema_filepath = SCHEMAS / "payees.json"


class InvoicesStream(TipaltiStream):
    name = "invoices"
    path = "/invoices"
    # Sandbox invoices may have null updatedDate. A date filter would omit them.
    schema_filepath = SCHEMAS / "invoices.json"

    def get_child_context(self, record, context):
        return InvoiceContext(
            invoice_id=record["id"], ref_code=record.get("refCode"), lines=record["lines"]
        )


class InvoiceLinesStream(Stream):
    """Reuse complete embedded lines, avoiding one API request per invoice."""

    name = "invoice_lines"
    parent_stream_type = InvoicesStream
    primary_keys = ["invoice_id", "id"]  # noqa: RUF012 - SDK class default, not ClassVar.
    schema: ClassVar[dict] = json.loads((SCHEMAS / "invoice_lines.json").read_text())

    def _get_state_partition_context(self, context):
        # Full-table child records need no bookmarks or invoice payloads in state.
        return None

    def get_records(self, context):
        for line in context["lines"]:
            yield {**line, "invoice_id": context["invoice_id"]}


class InvoiceAttachmentsStream(Stream):
    """Invoice files are only available from the Payer SOAP API, one call per bill."""

    name = "invoice_attachments"
    parent_stream_type = InvoicesStream
    primary_keys = ["invoice_id"]  # noqa: RUF012 - SDK class default, not ClassVar.
    schema: ClassVar[dict] = json.loads((SCHEMAS / "invoice_attachments.json").read_text())

    def _get_state_partition_context(self, context):
        return None

    def get_records(self, context):
        if not (self.config.get("payer_name") and self.config.get("soap_api_key")):
            return
        if not context["ref_code"]:
            return
        file = get_payee_invoice_file(
            self.config["soap_url"],
            self.config["payer_name"],
            self.config["soap_api_key"],
            context["ref_code"],
        )
        if file:
            yield {"invoice_id": context["invoice_id"], "ref_code": context["ref_code"], **file}


class GlAccountsStream(TipaltiStream):
    name = "gl_accounts"
    path = "/gl-accounts"
    schema_filepath = SCHEMAS / "gl_accounts.json"


class PaymentTermsStream(TipaltiStream):
    name = "payment_terms"
    path = "/payment-terms"
    schema_filepath = SCHEMAS / "payment_terms.json"


class PaymentsStream(TipaltiStream):
    name = "payments"
    path = "/payments"
    schema_filepath = SCHEMAS / "payments.json"


class PayerEntitiesStream(TipaltiStream):
    name = "payer_entities"
    path = "/payer-entities"
    schema_filepath = SCHEMAS / "payer_entities.json"


class CustomFieldsStream(TipaltiStream):
    name = "custom_fields"
    path = "/custom-fields"
    schema_filepath = SCHEMAS / "custom_fields.json"

    def get_child_context(self, record, context):
        return {"custom_field_id": record["id"], "value_type": record["valueType"]}


class CustomFieldValueOptionsStream(TipaltiStream):
    name = "custom_field_value_options"
    path = "/custom-fields/{custom_field_id}/value-options"
    parent_stream_type = CustomFieldsStream
    primary_keys = ["custom_field_id", "id"]  # noqa: RUF012 - SDK class default, not ClassVar.
    schema_filepath = SCHEMAS / "custom_field_value_options.json"

    def _get_state_partition_context(self, context):
        # Full-table metadata needs no per-field bookmarks.
        return None

    def get_records(self, context):
        # TEXT fields have no selectable options; do not call their options endpoint.
        if context["value_type"] == "LIST":
            yield from super().get_records(context)

    def post_process(self, row, context=None):
        assert context is not None  # Options are always requested through their parent field.
        return {**row, "custom_field_id": context["custom_field_id"]}


class TaxCodesStream(TipaltiStream):
    name = "tax_codes"
    path = "/tax-codes"
    schema_filepath = SCHEMAS / "tax_codes.json"
