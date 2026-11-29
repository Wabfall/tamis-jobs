# tests/test_config.py
import pytest

from src.config import MailConfig, _expand, load_config
from tests.conftest import EXAMPLE_CONFIG


def test_expand_substitutes_environment_variable(monkeypatch):
    monkeypatch.setenv("MY_TOKEN", "abc123")
    assert _expand("${MY_TOKEN}") == "abc123"


def test_expand_leaves_plain_strings_untouched():
    assert _expand("plain") == "plain"


def test_expand_passes_through_non_strings():
    assert _expand(42) == 42


def test_expand_raises_on_missing_variable(monkeypatch):
    monkeypatch.delenv("ABSENT_VAR", raising=False)
    with pytest.raises(ValueError, match="ABSENT_VAR"):
        _expand("${ABSENT_VAR}")


def test_load_config_reads_the_real_file(monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    cfg = load_config(EXAMPLE_CONFIG)

    assert cfg.telegram.token == "t"
    assert cfg.telegram.chat_id == "42"
    assert cfg.search.alert_threshold > cfg.search.digest_threshold
    # FR rather than ES: France is the target under the France profile as under
    # the Europe profile, so the assertion survives a switch either way.
    # Written on ES, it broke at the first retargeting — which teaches nothing
    # about loading the config, which is what it tests.
    assert "FR" in cfg.search.countries
    assert "/" in cfg.llm.scoring_model  # slug OpenRouter, ex. qwen/qwen3-...
    assert cfg.finance.baseline_city in cfg.finance.cities


def test_every_configured_company_has_a_known_ats(monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    cfg = load_config(EXAMPLE_CONFIG)

    # Derive from the registry rather than restating it: a hardcoded list here
    # drifts the moment a family is added, and fails on the new family instead
    # of on the typo it was written to catch.
    from src import extensions
    from src.main import _ATS_CLASSES

    known = set(_ATS_CLASSES) | set(extensions.current().ats)
    for company in cfg.companies:
        assert company.ats in known, (
            f"{company.board} has unknown ats {company.ats}"
        )


def test_weights_sum_to_one_hundred(monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    cfg = load_config(EXAMPLE_CONFIG)
    assert sum(cfg.search.weights.values()) == 100




def test_the_alert_threshold_stays_reachable_without_passion(monkeypatch):
    """A European data position has no music/football link: passion = 0.

    The reachable ceiling is therefore (100 - passion weight). A threshold
    above that ceiling does not mean "great opportunity" but "music or football
    only", and the immediate alert channel dies silently for the core of the
    market. Weights and threshold are not two independent settings: this test
    holds the link.
    """
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    cfg = load_config(EXAMPLE_CONFIG)

    # The computation lives in the preferences form, which refuses an
    # unreachable threshold: config.yml and /board/preferences obey the same
    # rule.
    from src.user_prefs import alert_ceiling

    reachable = alert_ceiling(cfg.search.weights)

    assert reachable >= cfg.search.alert_threshold, (
        f"alert_threshold={cfg.search.alert_threshold} mais un poste data "
        f"excellent plafonne a {reachable} : l'alerte ne se declencherait "
        f"que sur les themes passion."
    )


def test_the_digest_threshold_admits_an_ordinary_good_job(monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    cfg = load_config(EXAMPLE_CONFIG)

    from src.user_prefs import digest_floor

    assert digest_floor(cfg.search.weights) >= cfg.search.digest_threshold


class TestCompanyEntries:
    """Guards on config.yml itself, where a typo is silent and expensive."""

    def _companies(self):
        import yaml
        raw = yaml.safe_load(open(EXAMPLE_CONFIG, encoding="utf-8"))
        return [
            (theme, entry)
            for theme, entries in raw["companies"].items()
            for entry in entries
        ]

    def test_every_ats_is_one_the_bot_can_build(self):
        """An unknown ats is logged and skipped at runtime — silently missing."""
        from src import extensions
        from src.main import _ATS_CLASSES

        known = set(_ATS_CLASSES) | set(extensions.current().ats)
        unknown = {
            entry["ats"] for _, entry in self._companies()
            if entry["ats"] not in known
        }
        assert unknown == set()

    def test_every_entry_is_addressable(self):
        """Workday needs tenant and site; the others need a board."""
        def addressable(entry):
            if entry["ats"] == "workday":
                return bool(entry.get("tenant") and entry.get("site"))
            return bool(entry.get("board"))

        assert [e for _, e in self._companies() if not addressable(e)] == []

    def test_every_entry_carries_a_known_tier(self):
        bad = {
            entry.get("tier") for _, entry in self._companies()
            if entry.get("tier") not in {"S", "A", "B", "C"}
        }
        assert bad == set()

    def test_no_board_is_configured_twice_in_the_same_theme(self):
        """A duplicate costs a full extra fetch cycle and shows up nowhere."""
        import collections

        seen = collections.Counter(
            (theme, entry["ats"], entry.get("board") or entry.get("tenant"))
            for theme, entry in self._companies()
        )
        assert [k for k, n in seen.items() if n > 1] == []








def test_a_missing_preferences_block_disables_the_rules():
    """No `preferences` block must break anything: the scales are empty, so
    each rule returns 0 and the score stays what it was."""
    from src.config import PreferenceConfig

    prefs = PreferenceConfig()
    assert prefs.region_bonus == {}
    assert prefs.title_penalty == {}
    assert prefs.paris_tier_ladder == {}


def test_the_search_terms_left_config_yml_for_the_search_plan(monkeypatch):
    """Batch 5 of open preferences: what is asked of the sources comes from the
    accounts' preferences (`src/search_plan.py`). `config.yml` only keeps the
    quotas; a former `search_terms` key would be refused at load time rather
    than silently ignored."""
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    cfg = load_config(EXAMPLE_CONFIG)

    for source in (cfg.francetravail, cfg.amazon):
        assert not hasattr(source, "search_terms"), source
    # National sources sweep France in one go: their quota covers the 15 terms
    # of account #1 in one cycle (the private ones: perso_tests).
    assert cfg.francetravail.max_queries_per_cycle >= 15
    assert cfg.board_search_terms == 2






def test_the_mail_section_is_optional(tmp_path, monkeypatch):
    """A config.yml from before this batch must keep loading: the section came
    after the first go-live, and the VPS file is only overwritten at the next
    deployment."""
    import yaml

    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    with open(EXAMPLE_CONFIG, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    raw.pop("mail", None)
    path = tmp_path / "sans-mail.yml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")

    cfg = load_config(str(path))

    assert cfg.mail.senders          # the default platforms
    assert cfg.mail.sync_hours == 1


def test_the_mail_section_wins_over_the_defaults(tmp_path, monkeypatch):
    """The file is really read, not just assumed: the values shipped in
    config.yml are the dataclass's, so only a section that differs from them
    proves that `load_config` looks at it."""
    import yaml

    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    with open(EXAMPLE_CONFIG, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    raw["mail"] = {
        "senders": ["exemple.fr"],
        "sync_hours": 6,
        "catchup_days": 30,
        "batch_size": 7,
    }
    path = tmp_path / "autre-mail.yml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")

    cfg = load_config(str(path))

    assert cfg.mail.senders == ["exemple.fr"]
    assert cfg.mail.sync_hours == 6
    assert cfg.mail.catchup_days == 30
    assert cfg.mail.batch_size == 7


def test_the_mail_defaults_hold_the_hourly_rhythm():
    """A config.yml from before this batch falls back on these values: one
    cycle per hour, three days of catch-up, fifty emails per pass."""
    defaults = MailConfig()

    assert defaults.sync_hours == 1
    assert defaults.catchup_days == 3
    assert defaults.batch_size == 50


def _config_with_mail(tmp_path, section, name="mail-modifie.yml"):
    """The real config.yml, its `mail` section replaced by `section`."""
    import yaml

    with open(EXAMPLE_CONFIG, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    raw["mail"] = section
    path = tmp_path / name
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    return str(path)


def test_a_scalar_senders_is_refused_rather_than_opening_the_mailbox(
    tmp_path, monkeypatch
):
    """`senders: free-work.com` is the natural mistake when reducing the list
    to a single domain, and it is silent: `build_query` would iterate the
    string character by character and ask for `from:f OR from:r OR ...`. The
    `q=` query being the batch's only safeguard — the scope is `gmail.readonly`
    on the whole mailbox —, a slice of private mail would go into the container
    and then into the model. We refuse to start."""
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    path = _config_with_mail(tmp_path, {"senders": "free-work.com"})

    with pytest.raises(ValueError, match="senders"):
        load_config(path)


def test_the_mail_numbers_are_converted_like_the_rest_of_the_file(
    tmp_path, monkeypatch
):
    """`catchup_days: "3"` would load quietly and only fail weeks later, in the
    catch-up `timedelta` — precisely when the window was meant to save the day.
    FinanceConfig already converts."""
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    path = _config_with_mail(
        tmp_path, {"sync_hours": "2", "catchup_days": "5", "batch_size": "20"}
    )

    cfg = load_config(path)

    assert cfg.mail.sync_hours == 2
    assert cfg.mail.catchup_days == 5
    assert cfg.mail.batch_size == 20
    for value in (cfg.mail.sync_hours, cfg.mail.catchup_days, cfg.mail.batch_size):
        assert isinstance(value, int)


@pytest.mark.parametrize("key, value", [
    ("batch_size", 0), ("sync_hours", 0), ("catchup_days", -1),
])
def test_a_null_or_negative_mail_number_is_refused(key, value, tmp_path, monkeypatch):
    """`batch_size: 0` would freeze the tracking forever: one query per hour,
    no email read, a window that never moves, and `/tracking` that simply looks
    calm."""
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    path = _config_with_mail(tmp_path, {key: value})

    with pytest.raises(ValueError, match=key):
        load_config(path)


def test_an_empty_mail_section_falls_back_to_the_defaults(tmp_path, monkeypatch):
    """Commenting out the four lines under `mail:` to "go back to the defaults"
    is a natural move, and it leaves `mail: None`: the whole bot went down."""
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    path = _config_with_mail(tmp_path, None, name="mail-vide.yml")

    cfg = load_config(path)

    assert cfg.mail.senders
    assert cfg.mail.sync_hours == 1


def test_every_configured_model_has_a_price(monkeypatch):
    """A model without a price counts as 0 EUR. Changing model without copying
    its price would suggest, on the admin page, an intact budget."""
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    cfg = load_config(EXAMPLE_CONFIG)

    for model in (cfg.llm.scoring_model, cfg.llm.application_model):
        assert cfg.llm.price_per_mtok_in[model] > 0
        assert cfg.llm.price_per_mtok_out[model] > 0


def test_prices_default_to_empty_tables():
    """Tests and scripts build LLMConfig by hand: prices must stay optional."""
    from src.config import LLMConfig

    cfg = LLMConfig(scoring_model="a/b", application_model="c/d")

    assert cfg.price_per_mtok_in == {}
    assert cfg.price_per_mtok_out == {}


def test_multi_user_scoring_is_on_in_the_real_file(monkeypatch):
    """Since 2026-11-06, each account is rated on its own expectations.

    With the flag down, every board showed account no. 1's ranking and only
    its criteria drove collection: another account's expectations were saved
    and had no effect at all. Lowering it again is the rollback, through a
    commit, not an accident.
    """
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")

    cfg = load_config(EXAMPLE_CONFIG)

    assert cfg.search.multi_user_scoring is True


def test_multi_user_scoring_defaults_to_false_when_absent():
    from src.config import SearchConfig

    search = SearchConfig(
        alert_threshold=74, digest_threshold=55, digest_size=5,
        max_age_days=45, countries=["FR"], weights={"growth": 100},
        data_signals=["data"], role_signals=["engineer"],
        titles_exclude=[], company_blacklist=[],
    )

    assert search.multi_user_scoring is False


def test_multi_user_scoring_and_prices_are_read_from_yaml(tmp_path):
    file = tmp_path / "config.yml"
    file.write_text(
        "telegram: {token: t, chat_id: '1'}\n"
        "search:\n"
        "  alert_threshold: 74\n"
        "  digest_threshold: 55\n"
        "  countries: [FR]\n"
        "  weights: {growth: 100}\n"
        "  data_signals: [data]\n"
        "  role_signals: [engineer]\n"
        "  titles_exclude: []\n"
        "  multi_user_scoring: true\n"
        "llm:\n"
        "  scoring_model: a/b\n"
        "  application_model: c/d\n"
        "  scoring_price_eur_per_mtok: {input: 0.2}\n"
        "finance:\n"
        "  current_net_monthly: 2000\n"
        "  baseline_city: nantes\n"
        "  cities: {nantes: {rent: 800, living: 600, tax_rate: 0.2}}\n",
        encoding="utf-8",
    )

    cfg = load_config(str(file))

    assert cfg.search.multi_user_scoring is True
    # A missing key keeps its default value: an input price alone must not
    # reset the output to zero, or the budget would only count half of the
    # spending.
    assert cfg.llm.scoring_price_eur_per_mtok == {"input": 0.2, "output": 0.55}


def test_the_scoring_price_of_the_real_file_is_known(monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")

    cfg = load_config(EXAMPLE_CONFIG)

    price = cfg.llm.scoring_price_eur_per_mtok
    assert price["input"] > 0 and price["output"] > 0


def test_the_chat_id_is_optional_now_that_accounts_link_themselves(monkeypatch):
    """Each account links itself from /preferences. TELEGRAM_CHAT_ID now only
    serves to link account #1 at first start: a fresh deployment must be able
    to do without it without the config refusing to load."""
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    cfg = load_config(EXAMPLE_CONFIG)

    assert cfg.telegram.chat_id == ""


def test_expand_optional_keeps_a_value_that_is_set(monkeypatch):
    from src.config import _expand_optional

    monkeypatch.setenv("SOME_CHAT", "42")

    assert _expand_optional("${SOME_CHAT}") == "42"
    assert _expand_optional(None) == ""
