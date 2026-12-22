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


def test_a_model_without_a_price_is_refused():
    config = {
        "providers": {"p": {"type": "ollama", "base_url": "http://x"}},
        "aliases": {"smart": [{"provider": "p", "model": "m"}]},
    }
    with pytest.raises(ValidationError, match="no price for p model 'm'"):
        GatewayConfig.model_validate(config)
