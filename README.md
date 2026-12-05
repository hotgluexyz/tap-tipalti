# tap-tipalti

Initial read-only Tipalti REST v1 Singer tap, built from Hotglue's tap Cookiecutter.
Python 3.10; `hotglue-singer-sdk==1.0.54`.

## Streams

| Stream | Endpoint | Key |
| --- | --- | --- |
| `payees` | `/payees` | `id` |
| `invoices` | `/invoices` | `id` |
| `invoice_lines` | Embedded invoice lines | `invoice_id`, `id` |
| `invoice_attachments` | SOAP `GetPayeeInvoiceFile` per invoice | `invoice_id` |
| `gl_accounts` | `/gl-accounts` | `id` |
| `payment_terms` | `/payment-terms` | `id` |
| `payments` | `/payments` | `id` |
| `payer_entities` | `/payer-entities` | `id` |
| `custom_fields` | `/custom-fields` | `id` |
| `custom_field_value_options` | `/custom-fields/{custom_field_id}/value-options` | `custom_field_id`, `id` |
| `tax_codes` | `/tax-codes` | `id` |

All streams currently use full-table replication. Sandbox invoices include null
`updatedDate` values; filtering only on this field can omit invoices. Tipalti also
documents that custom-field-only edits do not advance `updatedDate`. Incremental
invoice extraction needs a verified reconciliation strategy before enabling it.
Payments also use full-table replication: filtering on submission date would miss
later status changes. The tap does not filter bill or payment statuses; eligibility
belongs in the demo ETL.

Invoice lines preserve decimal amounts, account/tax IDs and custom field values.
They are read from the documented embedded `lines` array, not requested again.
Cursor pagination uses `page-size`, `page-cursor`, and `pageInfo.nextPageCursor`.
Requests retry at most five times on transient failures, honoring `Retry-After`.

Custom-field options are fetched only for `LIST` fields, including inactive fields
and options so downstream mappings can still resolve older records. Each option
carries `custom_field_id` and any payer-entity restrictions. Selecting only the
options stream still traverses its parent fields. `TEXT` fields make no options
request. The metadata streams do not silently filter inactive tax codes or options.

Payments preserve submitted, withdrawn and paid amounts separately, as well as
currency, payee/payer IDs, status, completion dates, fees, exchange rates, tax and
custom fields. The documented payment response has no per-invoice allocations or
funding-account identifier. The tap does not manufacture these relationships.

## Install and run

```bash
uv venv --python 3.10 --seed .venv
uv pip install --python .venv/bin/python -e .
mkdir -p .secrets
.venv/bin/tap-tipalti --config .secrets/config.json --discover > .secrets/catalog.json
```

Select the intended streams and fields in the catalog before running:

```bash
.venv/bin/tap-tipalti --config .secrets/config.json --catalog .secrets/catalog-selected.json
```

Keep credentials, catalogs, state and Singer output in ignored `.secrets/` directories.

## Configuration

Required: `client_id`, `client_secret`. Optional:

* `api_url`: defaults to `https://api-sb.tipalti.com/api/v1`.
* `token_url`: defaults to `https://sso.sandbox.tipalti.com/connect/token`.
* `scope`: space-separated OAuth scopes; defaults to the eight read scopes below.
* `page_size`: 1–200, default 100.
* `payer_name`, `soap_api_key`: Payer SOAP API credentials for `invoice_attachments`.
  The key is the Hub's master API key (Administration → API integration → API keys);
  the payer name must match the Hub exactly. Without both, the stream emits nothing.
* `soap_url`: defaults to `https://api.sandbox.tipalti.com/v14/PayerFunctions.asmx`;
  production uses `https://api.tipalti.com/v14/PayerFunctions.asmx`.

Tipalti's REST API cannot download bill files, so `invoice_attachments` makes one
SOAP call per invoice by `refCode` and emits the file as base64 `content` with its
`file_name` and `file_size`. Bills without a file emit nothing. Other SOAP errors fail
the sync; HTTP 429, 5xx and connection errors retry like REST requests, re-signing
each attempt. Select the stream only when attachments are needed.

Direct standalone testing uses OAuth client credentials, with no refresh token or
browser consent. Set `_refresh_token_via_hg_api` to `false` in standalone configs.
For a correctly linked Hotglue connection, leave the SDK's token-refresh integration
enabled; `access_token_support` exposes the authenticator and token endpoint.
One authenticator is shared by this tap's streams, never between tap instances.

Required scopes for this version:

* `tipalti.api.payee.read`
* `tipalti.api.invoice.read`
* `tipalti.api.gl-account.read`
* `tipalti.api.payment-term.read`
* `tipalti.api.payment.read`
* `tipalti.api.payer-entity.read`
* `tipalti.api.custom-field.read`
* `tipalti.api.tax-code.read`

For production set **both** URLs explicitly to `https://api-p.tipalti.com/api/v1`
and `https://sso.tipalti.com/connect/token`.

## Validation and remaining demo work

Local sandbox sync validated cursor pagination with page size 1 and extracted
5 payees, 9 invoices, 6 invoice lines, 17 GL accounts, 5 payment terms,
2 payments and 2 payer entities. All 46 records passed JSON Schema validation and
conversion through official `target-parquet`; decimal amounts and relationships
were checked after reading the Parquet output.

The sandbox has no custom fields or tax codes, so populated custom-field, value-option
and tax-code responses are covered by mocked HTTP contract tests, **not live acceptance**.
Both live payments are `SUBMITTED`, so a completed payment example is still needed
for the end-to-end reconciliation demo. Paid/rejected statuses and nullable nested
payment data are covered by the contract tests without filtering source records.

Invoice attachment access, funding-account access and per-bill payment allocations
still need verification with Tipalti.
Reference-data writes into Tipalti, Rillet ETLs and Hotglue deployment are separate
from this read-only tap.

Schemas are resolved from Tipalti's published endpoint OpenAPI definitions:
[invoices](https://documentation.tipalti.com/reference/get_api-v1-invoices),
[payments](https://documentation.tipalti.com/reference/get_api-v1-payments),
[payer entities](https://documentation.tipalti.com/reference/get_api-v1-payer-entities),
[custom fields](https://documentation.tipalti.com/reference/get_api-v1-custom-fields),
[value options](https://documentation.tipalti.com/reference/get_api-v1-custom-fields-id-value-options),
[tax codes](https://documentation.tipalti.com/reference/get_api-v1-tax-codes), and the
equivalent payees, gl-accounts and payment-terms pages. Live invoice `links` are nullable,
unlike the published schema. Payee check details also use the earlier tap definition's
known properties because the public OpenAPI leaves that object untyped.

## Tests

```bash
uv pip install --python .venv/bin/python -e . pytest responses
.venv/bin/python -m pytest tests
```
