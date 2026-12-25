import pytest
from pydantic import ValidationError

from app.config import GatewayConfig, load_config


def test_shipped_config_is_valid_and_has_the_spec_aliases():
    assert {"smart", "cheap"} <= load_config().aliases.keys()


def test_private_text_only_goes_to_providers_that_do_not_train_on_it():
    aliases = load_config().aliases
    used = {
        target.provider for name in ("private-smart", "private-cheap") for target in aliases[name]
    }
    assert used == {"openai", "anthropic", "bedrock", "groq", "cloudflare", "ollama"}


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


def test_private_answers_are_never_cached():
    config = load_config()
    assert "smart" in config.cached_aliases
    assert not [alias for alias in config.cached_aliases if alias.startswith("private")]


def test_an_unknown_cached_alias_is_refused():
    config = {"providers": {}, "aliases": {}, "cached_aliases": ["smrt"]}
    with pytest.raises(ValidationError, match="smrt"):
        GatewayConfig.model_validate(config)


def test_a_base_url_can_need_an_env_var():
    cloudflare = load_config().providers["cloudflare"]
    env = {"CLOUDFLARE_API_TOKEN": "k"}
    assert not cloudflare.is_configured(env)
    env["CLOUDFLARE_ACCOUNT_ID"] = " abc123 "
    assert cloudflare.is_configured(env)
    assert cloudflare.resolve_base_url(env) == (
        "https://api.cloudflare.com/client/v4/accounts/abc123/ai/v1"
    )
