"""Singer tap for Tipalti REST API v1."""

from functools import cached_property

from hotglue_singer_sdk import Tap
from hotglue_singer_sdk import typing as th

from tap_tipalti.auth import TipaltiAuthenticator
from tap_tipalti.streams import (
    CustomFieldsStream,
    CustomFieldValueOptionsStream,
    GlAccountsStream,
    InvoiceAttachmentsStream,
    InvoiceLinesStream,
    InvoicesStream,
    PayeesStream,
    PayerEntitiesStream,
    PaymentsStream,
    PaymentTermsStream,
    TaxCodesStream,
)


class TapTipalti(Tap):
    name = "tap-tipalti"
    config_jsonschema = th.PropertiesList(
        th.Property("client_id", th.StringType, required=True),
        th.Property("client_secret", th.StringType, required=True),
        th.Property(
            "scope",
            th.StringType,
            default=(
                "tipalti.api.payee.read tipalti.api.invoice.read "
                "tipalti.api.gl-account.read tipalti.api.payment-term.read "
                "tipalti.api.payment.read tipalti.api.payer-entity.read "
                "tipalti.api.custom-field.read tipalti.api.tax-code.read"
            ),
        ),
        th.Property("api_url", th.StringType, default="https://api-sb.tipalti.com/api/v1"),
        th.Property(
            "token_url", th.StringType, default="https://sso.sandbox.tipalti.com/connect/token"
        ),
        th.Property("page_size", th.IntegerType, default=100),
        # invoice_attachments needs the Payer SOAP API; without these it emits nothing.
        th.Property("payer_name", th.StringType),
        th.Property("soap_api_key", th.StringType),
        th.Property(
            "soap_url",
            th.StringType,
            default="https://api.sandbox.tipalti.com/v14/PayerFunctions.asmx",
        ),
    ).to_dict()
    config_jsonschema["properties"]["page_size"].update(minimum=1, maximum=200)

    @cached_property
    def authenticator(self):
        return TipaltiAuthenticator(
            self.streams["invoices"], auth_endpoint=self.config["token_url"]
        )

    @classmethod
    def access_token_support(cls, connector=None):
        config = connector.config if connector is not None else {}
        return TipaltiAuthenticator, config.get(
            "token_url", "https://sso.sandbox.tipalti.com/connect/token"
        )

    def discover_streams(self):
        return [
            stream(tap=self)
            for stream in (
                PayeesStream,
                InvoicesStream,
                InvoiceLinesStream,
                InvoiceAttachmentsStream,
                GlAccountsStream,
                PaymentTermsStream,
                PaymentsStream,
                PayerEntitiesStream,
                CustomFieldsStream,
                CustomFieldValueOptionsStream,
                TaxCodesStream,
            )
        ]


if __name__ == "__main__":
    TapTipalti.cli()
