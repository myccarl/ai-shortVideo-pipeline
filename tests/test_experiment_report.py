from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from services.feedback.experiment_report import _comparable, _select, decide


def sample():
    return {k:dict(missing=[],single_factor=True,metrics=dict(
        views=views,completion_rate=cr,engagement_rate=er, engagement_source="platform"),
        publication=dict(title="杯子",cover="首帧",channel="自然",conditions="",manifest={"simulated":True},
                         published_at="2026-10-01T01:00:00+00:00")) for k,views,cr,er in [
            ("R",10000,.32,.05),("A",10000,.35,.052),("B",11000,.41,.056),("C",12000,.33,.05)]}


@pytest.mark.parametrize("completion,engagement,expected", [
    (.41,.056,"B"),(.38,.04,"B"),(.37,.056,None),(.35,.056,None),(.41,.038,None),
])
def test_margin_tie_and_interaction_protection(completion, engagement, expected):
    rows = sample()
    rows["B"]["metrics"].update(completion_rate=completion,engagement_rate=engagement)
    outcome = decide(rows)
    assert outcome["winner"] == expected
    assert outcome["learning"] == bool(expected)


def test_missing_arm_control_or_multiple_factors():
    rows = sample()
    rows["B"]["missing"] = ["999 views"]
    assert not decide(rows)["winner"]
    rows = sample()
    rows["R"]["missing"] = ["no control"]
    outcome = decide(rows)
    assert outcome["group_leader"] == "B" and outcome["relative_pp"] is None and not outcome["learning"]
    rows = sample()
    rows["B"]["single_factor"] = False
    assert decide(rows)["winner"] == "B" and not decide(rows)["learning"]
    assert not decide(rows,supported=False)["winner"]


@pytest.mark.parametrize("changed",[dict(cover="不同封面"),dict(channel="不同渠道"),dict(conditions="投放"),
                                    dict(published_at="2026-10-02T01:00:01Z")])
def test_confounders_exclude_group(changed):
    rows = sample()
    rows["B"]["publication"].update(changed)
    _comparable(rows)
    assert not decide(rows)["winner"]


def test_first_valid_snapshot_not_best_and_ineligible_publications():
    start = datetime.now(timezone.utc)
    pub = SimpleNamespace(id="p", label="B", account="one",platform="douyin",status="bound",version=1,
                          binding_version=1,manifest={},published_at=start,details=dict(traffic_type="organic",primary=True))
    exp = SimpleNamespace(platform="douyin", account="one",traffic_type="organic")
    def read(*times):
        history = {"p":{start+timedelta(hours=t):SimpleNamespace(
            id=str(t),import_id="i",revision=1,observed_source=str(t),line_no=2,created_at=start,
            metrics=dict(views=999 if t==72 else 2000,completion_rate=.4,engagement_rate=.04)
        ) for t in times}}
        return _select(exp,"B",[pub],history)
    assert read(24,72,73)["missing"] and read(24,72,73)["snapshot"]["id"] == "72"
    assert read(24,75)["missing"] and not read(74)["missing"]
    for changes in [dict(account="other"),dict(platform="other"),dict(status="deleted"),
                    dict(details={"traffic_type":"paid","primary":True}),dict(details={"primary":False})]:
        backup = deepcopy(pub)
        pub.__dict__.update(changes)
        assert read(73)["missing"]
        pub = backup
