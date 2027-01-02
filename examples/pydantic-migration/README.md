# Pydantic v2 Exported Schema & Contract-Diff Example

These files are **offline static fixtures** (`invoice-v1.json` and `invoice-v2.json`) representing tool definitions exported from Pydantic v2 models with `model_json_schema()`, so you can run `toolschema-doctor` without installing `pydantic`.

## Regenerate the fixtures

Run this optional snippet in `examples/pydantic-migration/` with Pydantic v2 installed. Run the CLI examples from the repository root.

```python
import json
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class CreateInvoiceV1(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: str = Field(description="External customer identifier.")
    currency: Literal["USD", "EUR"] = Field(
        default="USD", description="Three-letter ISO currency code."
    )
    amount_cents: int = Field(ge=1, description="Invoice total in minor units.")


class CreateInvoiceV2(BaseModel):
    model_config = ConfigDict(extra="forbid")
    customer_id: str = Field(description="External customer identifier.")
    currency: Literal["USD", "EUR", "GBP"] = Field(
        default="USD", description="Three-letter ISO currency code."
    )
    amount_cents: int = Field(ge=100, description="Invoice total in minor units.")
    memo: str = Field(description="Note printed on the invoice.")


for path, model in [("invoice-v1.json", CreateInvoiceV1), ("invoice-v2.json", CreateInvoiceV2)]:
    tool = {
        "name": "create_invoice",
        "description": "Create a customer invoice from an exported Pydantic v2 model.",
        "inputSchema": model.model_json_schema(),
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(tool, f, indent=2)
        f.write("\n")
```

## Check Provider Compatibility

```bash
toolschema-doctor check examples/pydantic-migration/invoice-v1.json
```

Expected exit code: `1` (4 compatibility errors across `openai-strict` and `gemini`: `TSD006` for `additionalProperties`, `minimum`, and `default`, plus `TSD005` because `currency` has a default and is omitted from `required`).

## Diff Input & Output Contracts

Check caller-to-tool input compatibility (`--direction input`):

```bash
toolschema-doctor diff \
  examples/pydantic-migration/invoice-v1.json \
  examples/pydantic-migration/invoice-v2.json \
  --direction input
```

Expected exit code: `1`, reporting 2 breaking input changes:
- `[BREAKING] TSD105` at `$.properties.amount_cents.minimum`: tightened from `1` to `100`
- `[BREAKING] TSD103` at `$.properties.memo`: added new required property `'memo'`

Check tool-to-caller output compatibility (`--direction output`):

```bash
toolschema-doctor diff \
  examples/pydantic-migration/invoice-v1.json \
  examples/pydantic-migration/invoice-v2.json \
  --direction output
```

Expected exit code: `1`, reporting 2 breaking output changes:
- `[BREAKING] TSD105` at `$.properties.currency.enum`: added new output enum value `['GBP']`
- `[BREAKING] TSD105` at `$.properties.memo`: added output property `'memo'` rejected by baseline `additionalProperties: false`
