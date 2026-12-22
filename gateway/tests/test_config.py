import pytest
from pydantic import ValidationError

from app.config import GatewayConfig, load_config


def test_shipped_config_is_valid_and_has_the_spec_aliases():
    assert {"smart", "cheap"} <= load_config().aliases.keys()


@pytest.mark.parametrize(
    "aliases", [{"smart": []}, {"smart": [{"provider": "typo", "model": "m"}]}]
)
def test_bad_alias_config_is_refused(aliases):
    with pytest.raises(ValidationError):
        GatewayConfig.model_validate({"providers": {}, "aliases": aliases})
