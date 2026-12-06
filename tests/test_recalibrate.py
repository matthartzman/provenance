"""Safe recalibration: a candidate replaces the installed calibration only when it is better and loses nothing."""

import copy
import json

from provenance.recalibrate import decide, install_if_better, log_row, summary

G_OWN, G_REC, G_ECE = "false-flag own", "recall unedited", "ece"


def cal(recall=0.84, own=0.006, ece=0.02, gens=None, gates=None, ai=669):
    gens = gens or {"claude": 0.56, "gemma4:latest": 0.71}
    return {"gates": gates or {G_OWN: True, G_REC: recall >= 0.85, G_ECE: True}, "counts": {"AI": ai},
            "lexicon_version": 3, "created": "2026-12-06T15:15:49",
            "metrics": {"recall_balanced": {"unedited": {"rate": recall}}, "ece": ece, "splice_f1": {"smoothed": 0.887},
                        "modes": {"strict": {"own_false_flag_rate": own, "recall": 0.64},
                                  "balanced": {"recall": recall, "by_generator": gens}}}}


def test_passing_more_checks_installs():
    ok, why = decide(summary(cal()), summary(cal(recall=0.86, gens={"claude": 0.60, "gemma4:latest": 0.75})))
    assert ok and "passes 3 of 3 checks (was 2)" in why[0]


def test_never_loses_a_passing_check():
    new = cal(recall=0.90, gates={G_OWN: False, G_REC: True, G_ECE: True})
    ok, why = decide(summary(cal()), summary(new))
    assert not ok and "false-flag own" in why[0]


def test_a_weak_source_may_not_get_worse_even_if_the_total_rises():
    new = cal(recall=0.86, gens={"claude": 0.49, "gemma4:latest": 0.80})
    ok, why = decide(summary(cal()), summary(new))
    assert not ok and "claude" in why[0] and "56% to 49%" in why[0]


def test_same_checks_needs_more_recall_and_no_more_false_flags():
    assert decide(summary(cal()), summary(cal(recall=0.845)))[0]
    assert not decide(summary(cal()), summary(cal(recall=0.845, own=0.009)))[0]
    assert not decide(summary(cal()), summary(cal(recall=0.842)))[0]


def test_install_backs_up_the_old_one_and_logs_numbers_only(tmp_path):
    installed, candidate = tmp_path / "model.json", tmp_path / "model_candidate.json"
    installed.write_text(json.dumps(cal()), encoding="utf-8")
    candidate.write_text(json.dumps(cal(recall=0.86, gens={"claude": 0.60, "gemma4:latest": 0.75})), encoding="utf-8")
    ok, why, backup = install_if_better(installed, candidate, stamp="2026-12-07_0900")
    assert ok and backup.name == "model_2026-12-07_0900.json" and json.loads(backup.read_text())["metrics"]["ece"] == 0.02
    assert json.loads(installed.read_text())["metrics"]["recall_balanced"]["unedited"]["rate"] == 0.86
    assert not candidate.exists()
    row = log_row(summary(json.loads(installed.read_text())), ok, why)
    assert row["installed"] == "yes" and row["recall_unedited_balanced"] == 0.86 and row["checks_passed"] == "3/3"


def test_a_worse_candidate_is_kept_aside(tmp_path):
    installed, candidate = tmp_path / "model.json", tmp_path / "model_candidate.json"
    installed.write_text(json.dumps(cal()), encoding="utf-8")
    candidate.write_text(json.dumps(cal(recall=0.80)), encoding="utf-8")
    ok, why, backup = install_if_better(installed, candidate, stamp="x")
    assert not ok and backup is None and candidate.exists()
    assert json.loads(installed.read_text())["metrics"]["recall_balanced"]["unedited"]["rate"] == 0.84


def test_the_command_installs_a_better_candidate_and_logs_it(tmp_path, monkeypatch):
    import typer
    from typer.testing import CliRunner

    import provenance.cli as cli
    (tmp_path / "calibration").mkdir()
    installed = tmp_path / "calibration" / "model.json"
    installed.write_text(json.dumps({**cal(), "window_words": 300}), encoding="utf-8")
    seen = {}

    def fake_calibrate(**kw):
        seen.update(kw)
        kw["out"].write_text(json.dumps(cal(recall=0.86, gens={"claude": 0.60, "gemma4:latest": 0.75})), encoding="utf-8")
        raise typer.Exit(1)  # a check failed in the candidate's own run: it is still compared
    monkeypatch.setattr(cli, "calibrate", fake_calibrate)
    r = CliRunner().invoke(cli.app, ["recalibrate", "--installed", str(installed)])
    assert r.exit_code == 0, r.output
    assert seen["window_words"] == 300 and seen["max_per_stratum"] == 300
    assert "Installed" in r.output and len(list((tmp_path / "calibration").glob("model_*.json"))) == 1
    log = (tmp_path / "reports" / "calibration_log.csv").read_text(encoding="utf-8")
    assert "yes,3/3,0.86" in log
