"""用 python3 check.py 执行回归测试。"""

import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from main import (
    CaseReader,
    TopicModel,
    process,
    Exporter,
    CASES,
    guard,
    AudienceService,
    Similarity,
)


class Replay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = CaseReader().load(CASES)
        cls.cases = {r["id"]: r for r in cls.raw}
        cls.pred = {r["id"]: r for r in process(cls.raw)}

    def test_nonempty(self):
        with self.assertRaises(ValueError):
            TopicModel().predict("  ")

    def test_require_columns(self):
        with TemporaryDirectory() as d:
            f = Path(d) / "invalid.csv"
            f.write_text("id,title\n1,xxx\n", encoding="utf8")
            with self.assertRaises(ValueError):
                CaseReader().load(f)

    def test_blank_and_duplicate(self):
        with TemporaryDirectory() as d:
            f = Path(d) / "blank.csv"
            for rows in ("1,A,演出中,C,   \n", "1,A,演出中,C,D\n1,A,演出中,C,E\n"):
                f.write_text("id,group,phase,title,text\n" + rows, encoding="utf8")
                with self.assertRaises(ValueError):
                    CaseReader().load(f)

    def test_live_review(self):
        before = process(self.raw)
        after = guard(self.raw)
        edits = [r["id"] for r, p in zip(before, after) if r["action"] != p["action"]]
        self.assertEqual(edits, ["T01", "T02"])

    def test_multitopic(self):
        self.assertEqual(set(self.pred["C03"]["tags"].split("+")), {"票务", "入场"})
        self.assertEqual(self.pred["C03"]["owner"], "验票主管")
        self.assertIn("退改", self.pred["C04"]["tags"])
        self.assertEqual(self.pred["C04"]["action"], "现场优先")

    def test_disputed_update(self):
        self.assertEqual(self.pred["C21"]["action"], "现场优先")
        self.assertEqual(self.pred["C02"]["action"], "专人跟进")

    def test_missing_source(self):
        for update in [{"confirmed": "否"}, {"source": ""}]:
            row = dict(self.cases["C11"], **update)
            self.assertNotEqual(process([row])[0]["action"], "直接告知")

    def test_version_and_channel(self):
        self.assertEqual(
            [self.pred[k]["action"] for k in ["C14", "C15", "C16"]],
            ["统一通知", "直接告知", "核对条件"],
        )

    def test_transport(self):
        self.assertEqual(self.pred["C05"]["owner"], "交通调度")
        self.assertEqual(self.pred["H02"]["action"], "现场优先")
        self.assertEqual(self.pred["H01"]["action"], "直接告知")

    def test_information_missing(self):
        self.assertEqual(self.pred["H03"]["action"], "统一通知")
        self.assertEqual(self.pred["H04"]["action"], "核对条件")
        self.assertEqual(self.pred["H05"]["action"], "现场优先")

    def test_out_of_scope(self):
        item = dict(self.cases["C11"], text="未知", confirmed="否")
        result = process([item])[0]
        self.assertEqual(result["tags"], "")
        self.assertEqual(result["action"], "核对条件")

    def test_reference_columns_never_decide(self):
        row = dict(
            self.cases["C03"],
            action="直接告知",
            tags="交通",
            title="交通",
            group="其他",
            id="99",
        )
        self.assertEqual(process([row])[0]["action"], "现场优先")

    def test_round_trip(self):
        with TemporaryDirectory() as d:
            f = Path(d) / "result.csv"
            Exporter().save(self.pred.values(), f)
            with f.open(encoding="utf-8-sig", newline="") as fp:
                out = list(csv.DictReader(fp))
            self.assertEqual(len(out), len(self.pred))
            self.assertTrue(
                all(
                    all(row[k] == v for k, v in p.items())
                    for row, p in zip(out, self.pred.values())
                )
            )

    def test_spreadsheet_text(self):
        with TemporaryDirectory() as d:
            f = Path(d) / "out.csv"
            Exporter().save([dict(self.pred["C13"], group="=2+2")], f)
            with f.open(encoding="utf-8-sig", newline="") as stream:
                self.assertEqual(next(csv.DictReader(stream))["group"], "'=2+2")

    def test_exclude_holdout(self):
        app = AudienceService()
        rows = app.train(persist=False)
        self.assertEqual(len(app.model.examples), 26)
        self.assertFalse(any(key.startswith("T") for key, *_ in app.model.examples))
        self.assertEqual(len(rows), 31)

    def test_persistence(self):
        model = Similarity().fit(
            self.raw[:2], {r["id"]: {"tags": "现场体验"} for r in self.raw[:2]}
        )
        with TemporaryDirectory() as d:
            f = Path(d) / "model.json"
            model.save(f)
            self.assertEqual(Similarity.load(f).predict("遮挡"), model.predict("遮挡"))

    def test_unknown_vector(self):
        model = Similarity().fit(self.raw[:1], {"C01": {"tags": "现场体验"}})
        self.assertEqual(model.predict("???"), ("", 0.0, ""))
        self.assertEqual(model.predict("退票", self.raw[0]["group"]), ("", 0.0, ""))

    def test_replay_consistency(self):
        app = AudienceService()
        rows = app.train(persist=False)
        pred = app.classify(rows)
        errors = [r["id"] for r in pred if app.labels[r["id"]]["action"] != r["action"]]
        self.assertEqual(errors, ["C19"])
        self.assertEqual(sum(r["action"] in {"现场优先", "专人跟进"} for r in pred), 15)

    def test_required_fields(self):
        self.assertEqual(len(self.cases), 31)
        self.assertTrue(all(c["source"].startswith("https://") for c in self.raw))

    def test_no_unverified_promises(self):
        r = dict(self.cases["C17"], confirmed="否")
        self.assertNotEqual(guard([r])[0]["action"], "直接告知")

    def example(self, text, phase="演出中"):
        case = dict(id="sample", group="试验", phase=phase, text=text)
        return guard([case])[0]

    def test_ordinary_questions(self):
        for text in ("请问明天几点开票", "如果演出中断会退票吗", "已入场，散场后还有地铁吗"):
            with self.subTest(text=text):
                self.assertEqual(self.example(text)["action"], "核对条件")

    def test_recovered(self):
        for text in (
            "音响已恢复，现在听得很清楚，谢谢",
            "音响静音，现在已恢复",
            "刚才听不清，现在已经恢复正常",
        ):
            with self.subTest(text=text):
                self.assertEqual(self.example(text)["action"], "核对条件")

    def test_incident_recurs(self):
        row = self.example("音响已恢复，但屏幕又黑屏了")
        self.assertEqual(row["owner"], "现场值班")

    def test_fault_with_other_issues(self):
        row = self.example("演出中断，要求退款并投诉")
        self.assertEqual(row["owner"], "现场值班")
        self.assertEqual(set(row["tags"].split("+")), {"现场体验", "退改", "权益争议"})

    def test_no_downgrade(self):
        self.assertEqual(self.example("有人晕倒，屏幕也黑屏了")["owner"], "现场应急")
        self.assertEqual(self.example("后排没有声音，能退票吗")["owner"], "场务")
        self.assertEqual(self.example("闸机故障，无法入场", "检票时")["owner"], "验票主管")

    def test_missing_or_invalid_source(self):
        for link in ("https://", "https://a b.com", "http://example.com"):
            item = dict(self.cases["T05"], source=link)
            self.assertEqual(guard([item])[0]["action"], "核对条件")

    def test_notice_conditions(self):
        self.assertEqual(guard([self.cases["T05"]])[0]["action"], "直接告知")
        for update in (
            {"confirmed": "否"},
            {"text": "演出取消，可电话查询退票。"},
            {"text": "演出取消，办理退票截至11月30日。"},
        ):
            case = dict(self.cases["T05"], **update)
            self.assertEqual(guard([case])[0]["action"], "核对条件")
        self.assertEqual(guard([self.cases["C19"]])[0]["action"], "核对条件")

    def test_csv_structure(self):
        with TemporaryDirectory() as d:
            path = Path(d) / "test.csv"
            for rows in (
                "id,group,phase,title,text\n",
                "id,group,phase,title,text,text\n1,g,演出中,t,a,b",
                "id,group,phase,title,text,source\n1,g,演出中,t,a",
                "id,group,phase,title,text\n1,g,演出钟,t,a",
            ):
                with self.subTest(rows=rows), self.assertRaises(ValueError):
                    path.write_text(rows, encoding="utf-8")
                    CaseReader().load(path)

    def test_same_event_never_retrieved(self):
        app = AudienceService()
        cases = app.train(persist=False)
        for case, row in zip(cases, app.classify(cases)):
            if row["similar_id"]:
                self.assertNotEqual(case["group"], self.cases[row["similar_id"]]["group"])

    def test_existing_export(self):
        with TemporaryDirectory() as d:
            path = Path(d) / "result.csv"
            path.write_text("保留原值", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                Exporter().save(self.pred.values(), path)
            self.assertEqual(path.read_text(encoding="utf-8"), "保留原值")

    def test_interruption_topic(self):
        self.assertIn("现场体验", self.pred["T02"]["tags"])
        self.assertEqual(self.example("演出中断", "散场后")["action"], "专人跟进")

    def test_weighted_retrieval(self):
        samples = [dict(id="a", group="a", text="甲乙"), dict(id="b", group="b", text="甲丙")]
        labels = {"a": {"tags": "入场"}, "b": {"tags": "交通"}}
        model = Similarity().fit(samples, labels)
        self.assertGreater(model.weights["甲乙"], model.weights["甲"])
        self.assertEqual(model.predict("甲乙"), ("a", 1.0, "入场"))
        self.assertEqual(model.predict("甲乙", "a")[0], "b")


if __name__ == "__main__":
    unittest.main(verbosity=2)
