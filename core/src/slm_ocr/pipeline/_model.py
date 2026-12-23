"""The base of the configuration models."""

from pydantic import BaseModel, ConfigDict


class ConfigModel(BaseModel):
    """A part of the configuration. It refuses a field it does not have.

    Values are not converted (``"32"`` is not 32), and a validation error does
    not quote what it was given, which may be a secret.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
        allow_inf_nan=False,
        hide_input_in_errors=True,
    )
