"""演出观众留言自动分类与分流。"""

import argparse
import csv
import json
import re
from collections import Counter
from dataclasses import dataclass
from html import escape
from inspect import getsourcelines
from math import log, sqrt
from pathlib import Path
from urllib.parse import urlsplit

TITLE = "演出观众留言自动分类与分流"
here = Path(__file__).resolve().parent
data = here / "data"
out = here / "results"
CASES = data / "cases.csv"
LABELS = data / "labels.csv"
MODEL = out / "model.json"
DISPATCH = out / "dispatch.csv"
EVALUATION = out / "evaluation.csv"
PAGE_FILE = here / "index.html"
PHASES = (
    "公告期",
    "开演前",
    "检票时",
    "开演时",
    "演出中",
    "散场前",
    "散场时",
    "散场后",
    "未知",
)


def readcsv(f):
    with Path(f).open(encoding="utf-8-sig", newline="") as h:
        return list(csv.DictReader(h))


def writecsv(path, header, rows):
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("w", encoding="utf-8-sig", newline="") as h:
        w = csv.writer(h)
        w.writerow(header)
        w.writerows(rows)


def view(title, lines, source=False):
    """离线页内嵌本次运行的源码和输出，移动页面时也能查看。"""
    font = "Menlo,Consolas,monospace" if source else "Arial,sans-serif"
    width = 1000
    height = 76 + len(lines) * 32
    bg, ink, accent = (
        ("#182e3b", "#f4faf9", "#80dbc8") if source else ("#ebf4f1", "#163e3b", "#00685c")
    )
    parts = [
        f'<svg viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg" '
        f'role="img" aria-label="{escape(title)}" xml:space="preserve">',
        f'<rect width="{width}" height="{height}" fill="{bg}"/>',
        f'<text x="24" y="36" font-size="23" fill="{accent}" font-weight="bold">{escape(title)}</text>',
    ]
    for i, line in enumerate(lines):
        parts.append(
            f'<text x="24" y="{72 + i * 32}" font-family="{font}" '
            f'font-size="{19 if source else 22}" fill="{ink}">{escape(line)}</text>'
        )
    return "".join(parts) + "</svg>"


def screens(func, summary, payload):
    lines, start = getsourcelines(func)
    code = [f"{start + i:>3}  {s.rstrip()}" for i, s in enumerate(lines)]
    source = view("核心代码   /   " + func.__name__, code, True)
    result = view("运行结果   /   " + TITLE, summary)
    print(*summary, sep="\n")
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace(
        "<", r"\u003c"
    )
    page = PAGE.replace("SOURCE_HERE", source).replace("RESULT_HERE", result)
    page = page.replace("CSV_HERE", DISPATCH.relative_to(here).as_posix())
    PAGE_FILE.write_text(page.replace("DATA_HERE", blob), encoding="utf-8")


class CaseReader:
    def load(self, path):
        rows, seen = [], set()
        with Path(path).open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            required = {"id", "group", "phase", "title", "text"}
            columns = reader.fieldnames or []
            if len(columns) != len(set(columns)):
                raise ValueError("CSV 表头中有重复字段")
            if not required.issubset(columns):
                raise ValueError("缺字段 " + str(required - set(reader.fieldnames or [])))
            for position, row in enumerate(reader, 2):
                if (
                    None in row
                    or None in row.values()
                    or any(not (row[k] or "").strip() for k in required)
                ):
                    raise ValueError(f"第{position}行字段为空或列数不符")
                item = {k: (v or "").strip() for k, v in row.items()}
                if item["phase"] not in PHASES:
                    raise ValueError(f"第{position}行阶段不正确，请填写规定阶段或“未知”")
                if item.get("confirmed", "") not in ("", "是", "否"):
                    raise ValueError(f"第{position}行 confirmed 应为是、否或留空")
                if item["id"] in seen:
                    raise ValueError("重复编号 " + item["id"])
                seen.add(item["id"])
                rows.append(item)
        if not rows:
            raise ValueError("CSV 没有数据行")
        return rows


@dataclass
class Prediction:
    topics: list[str]
    evidence: dict[str, list[str]]


class TopicModel:
    """四类业务主题可以同时出现。服务体验和权益问题另加标记。"""

    lexicon = {
        "票务": "开票 票价 选座 余票 订票 购票失败 扣款 订单 票档 票面 持票人 错票 印制 票务 电子票 售票时间",
        "交通": "候车 公交 轨道 接驳 停车 专车 末班 尾班 巴士 轻轨 入闸 地铁 港铁 出租车 的士 改道",
        "入场": "入场 进场 检票 验票 闸机 安检 入馆 原票可用 禁带 证件",
        "退改": "退票 退还票款 退换 退款 改签 取消 延期 改期 更换场次",
        "现场体验": "遮挡 受阻 听不清 听不见 看不见 视线 调座 坏点 音响 静音 演出中断 设备故障",
        "权益争议": "拒退 未获回复 宣传 退票期 维权 索赔 赔偿 投诉",
    }

    def predict(self, text):
        if not text.strip():
            raise ValueError("未输入内容")
        hits = {}
        for topic, words in self.lexicon.items():
            matched = [word for word in words.split() if word in text]
            if (
                topic == "票务"
                and set(matched) <= {"订票", "订单"}
                and re.search("退款|退票", text)
            ):
                continue
            if matched:
                hits[topic] = matched
        return Prediction(list(hits), hits)


@dataclass
class Routing:
    action: str
    owner: str
    reason: str


def verified_source(case):
    """核实状态由经办人填写。这里只检查标记与链接格式，不联网。"""
    url = case.get("source", "")
    if case.get("confirmed") != "是" or any(c.isspace() for c in url):
        return False
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and bool(parts.hostname)
    except ValueError:
        return False


class Dispatcher:
    """动作与分类分别判断。confirmed 表示当时有效的官方材料已核实，不能从相似度推定。"""

    def decide(self, case, prediction):
        phase = case["phase"]
        text = case["text"]
        tags = set(prediction.topics)

        def has(pattern):
            return bool(re.search(pattern, text))

        if has("受伤|踩踏|晕倒|呼救|失联|被困"):
            return Routing("现场优先", "现场应急", "出现可能危及人身安全的表述，立即人工核实")
        if phase in {"开演前", "开演时", "检票时", "演出中", "散场时", "散场前"}:
            if unresolved(
                text,
                r"拒绝入场|进不去|无法入场|不能进场|验票失败|显示.{0,10}已入场|刷不出|核验失败|无法进入场馆",
            ):
                return Routing("现场优先", "验票主管", "有入场障碍，先核对票证和核销时间")
            if (
                ("交通" in tags or phase == "散场时")
                and unresolved(
                    text,
                    r"滞留|拥堵|拥挤|停运|久候|延误|排长队|轮候.{0,6}(较长|较多)|等候.{0,5}较长",
                )
                and not has("已消散|解除拥堵")
            ):
                return Routing("现场优先", "交通调度", "现场运力可能不足，先核实地点和状况")
            if unresolved(text, r"受阻|听不清|听不见|看不见|遮挡|没声音|没有声音"):
                return Routing("现场优先", "场务", "仍有补救机会，核验区域并追踪处理效果")
        if (
            phase == "散场后"
            or "权益争议" in tags
            or has("拒绝|不同意|没到账|未到账|更换场次|补偿")
        ):
            return Routing("专人跟进", "售后负责人", "涉及个案或争议，保留同一责任人")
        if has("未定|另行|待定|稍后.{0,3}公布|尚待通知|批量|印制|印错"):
            return Routing("统一通知", "公告审核人", "批次问题或方案待定，合并核实后统一发布")
        if has("网上|线上|网购") and has("柜台|购票点|门市|线下") and "退改" in tags:
            return Routing(
                "核对条件", "信息补充", "并列显示两种渠道，未确认渠道前不选择个人退款路径"
            )
        if has("方式不同|分别办理|未前往|视情况|渠道不明|尚未确认"):
            return Routing("核对条件", "信息补充", "只补充缺失的渠道、场次或适用条件")
        verified = verified_source(case)
        if verified and phase in {"公告期", "散场前", "开演前"}:
            if (
                "退改" in tags
                and has("电话|电邮|邮箱")
                and has("查询|咨询")
                and has(r"截止|截至|期限|日之前|日前")
            ):
                return Routing(
                    "直接告知", "公告查询", "展示公告中的查询期限和联系方式，不承诺退款结果"
                )
            if "交通" in tags or has("原票可用|线上平台|现场交易|原路退|持完整门票|办理期限"):
                return Routing(
                    "直接告知", "公告查询", "仅展示经核实的对应公告，不推断个人资格或到账结果"
                )
        return Routing("核对条件", "信息补充", "缺少适用信息或依据，列出尚需核实的条件")


class Exporter:
    fields = [
        "id",
        "tags",
        "action",
        "owner",
        "reason",
        "features",
        "group",
        "source",
        "similar_id",
        "similarity",
        "suggested_tags",
    ]

    def save(self, rows, path, *, overwrite=False):
        def safe(v):
            return "'" + v if v.lstrip().startswith(("=", "+", "-", "@")) else v

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w" if overwrite else "x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=self.fields)
            writer.writeheader()
            for r in rows:
                writer.writerow({k: safe(str(r.get(k, ""))) for k in self.fields})


def process(cases):
    model, dispatcher = TopicModel(), Dispatcher()
    result = []
    for c in cases:
        p = model.predict(c["text"])
        action = dispatcher.decide(c, p)
        result.append(
            dict(
                id=c["id"],
                tags="+".join(p.topics),
                action=action.action,
                owner=action.owner,
                reason=action.reason,
                features="、".join(w for words in p.evidence.values() for w in words),
                group=c["group"],
                source=c.get("source", ""),
            )
        )
    return result


def unresolved(text, pattern):
    """按分句先后判断问题是否仍在持续，保留恢复后再次报障的情况。"""
    active = False
    for part in re.split(r"[，。！？；,;!?]|但是|但|不过", text):
        if re.search(r"是否|会不会|有没有|如果|假如|万一", part):
            continue
        if re.search(r"已(?:经)?恢复|已解决|已修好|恢复正常|现在正常", part):
            active = False
        elif re.search(pattern, part) and not re.search(
            r"未受阻|没有遮挡|没有(?:发生|出现)?(?:故障|中断|静音|停电)|并未|无故障", part
        ):
            active = True
    return active


def live_fault(text):
    fault = r"静音|断音|黑屏|中断|故障|停电|断电|无声|卡票|无法检票|刷不了|困在"
    return unresolved(text, fault)


def guard(cases):
    results = process(cases)
    live = {"检票时", "开演时", "演出中", "散场时"}
    for case, row in zip(cases, results):
        if case["phase"] not in live or row["action"] == "现场优先":
            continue
        if live_fault(case["text"]):
            row["action"] = "现场优先"
            row["owner"] = "现场值班"
            row["reason"] = "发现现场故障描述，先交值班人员核实。"
    return results


class Similarity:
    """用单字、相邻双字做 TF-IDF 最近邻检索。"""

    @staticmethod
    def terms(text):
        words = re.findall(r"[一-鿿a-z0-9]+", text.lower())
        return Counter(
            w[i : i + n] for w in words for n in (1, 2) for i in range(len(w) - n + 1)
        )

    def vector(self, text):
        vec = {
            t: (1 + log(v)) * self.weights[t]
            for t, v in self.terms(text).items()
            if t in self.weights
        }
        length = sqrt(sum(value**2 for value in vec.values())) or 1
        return {t: v / length for t, v in vec.items()}

    def fit(self, rows, labels):
        df = Counter()
        for row in rows:
            df.update(self.terms(row["text"]).keys())
        self.weights = {t: 1 + log((1 + len(rows)) / (1 + v)) for t, v in df.items()}
        self.examples = [
            (r["id"], r["group"], self.vector(r["text"]), labels[r["id"]]["tags"])
            for r in rows
        ]
        return self

    def predict(self, text, exclude=None):
        v = self.vector(text)
        top = ("", 0.0, "")
        for key, group, features, tags in self.examples:
            if group == exclude:
                continue
            score = sum(value * features.get(word, 0) for word, value in v.items())
            if score > top[1]:
                top = (key, score, tags)
        return top[0], round(top[1], 8), top[2]

    def save(self, path):
        path.write_text(json.dumps(self.__dict__, ensure_ascii=False), encoding="utf8")

    @classmethod
    def load(cls, path):
        model = cls()
        raw = json.loads(path.read_text(encoding="utf8"))
        model.weights = raw["weights"]
        model.examples = raw["examples"]
        return model


class AudienceService:
    def train(self, *, persist=True):
        rows = CaseReader().load(CASES)
        refs = readcsv(LABELS)
        labels = {r["id"]: r for r in refs}
        if len(labels) != len(refs) or set(labels) != {c["id"] for c in rows}:
            raise ValueError("标注编号必须与样本一一对应")
        if any(not r.get("tags") or not r.get("action") for r in refs):
            raise ValueError("标注缺少主题或动作")
        dev = [r for r in rows if r["id"].startswith(("C", "H"))]
        test = [r for r in rows if r["id"].startswith("T")]
        if not dev or not test or len(dev) + len(test) != len(rows):
            raise ValueError("回放样本应分为 C/H 开发组和 T 复测组")
        if {r["group"] for r in dev} & {r["group"] for r in test}:
            raise ValueError("开发组与复测组包含同一事件")
        self.model = Similarity().fit(dev, labels)
        if persist:
            MODEL.parent.mkdir(parents=True, exist_ok=True)
            self.model.save(MODEL)
            self.model = Similarity.load(MODEL)
        self.labels = labels
        return rows

    def classify(self, rows):
        result = guard(rows)
        for c, r in zip(rows, result):
            k, score, tags = self.model.predict(c["text"], c["group"])
            r["similar_id"] = k
            r["similarity"] = score
            r["suggested_tags"] = tags
        return result

    def evaluate(self, rows, pred):
        """把参考标注与分流结果按编号对应，单独计算动作和多标签指标。"""
        report = []
        for case, current, base in zip(rows, pred, process(rows), strict=True):
            key = case["id"]
            if key != current["id"]:
                raise ValueError("结果编号与输入顺序不一致")
            ref = self.labels[key]
            report.append(
                {
                    "编号": key,
                    "组别": "复测" if key.startswith("T") else "开发",
                    "参考主题": ref["tags"],
                    "规则主题": current["tags"],
                    "参考动作": ref["action"],
                    "基础动作": base["action"],
                    "复核动作": current["action"],
                    "负责人": current["owner"],
                    "相似编号": current["similar_id"],
                    "余弦相似度": current["similarity"],
                    "相似主题": current["suggested_tags"],
                }
            )
        writecsv(EVALUATION, list(report[0]), [r.values() for r in report])
        testing = [r for r in report if r["组别"] == "复测"]
        urgent = [r for r in report if r["参考动作"] == "现场优先"]
        errors = [r["编号"] for r in report if r["参考动作"] != r["复核动作"]]

        def same_tags(row, column):
            return set(row["参考主题"].split("+")) == set(row[column].split("+"))

        def people(column):
            return sum(r[column] in ("专人跟进", "现场优先") for r in report)

        def correct(column):
            return sum(r[column] == r["参考动作"] for r in testing)

        def missed(column):
            return sum(r[column] != "现场优先" for r in urgent)

        retrieval = sum(same_tags(r, "相似主题") for r in testing)
        theme = sum(same_tags(r, "规则主题") for r in report)
        total, n = len(report), len(testing)
        return [
            f"公开材料摘要    {total} 条    开发 {total - n} 条    T 组复测 {n} 条",
            f"T 组动作    基础规则一致 {correct('基础动作')}/{n}    加入值班复核后 {correct('复核动作')}/{n}",
            f"全部复测    动作一致 {total - len(errors)}/{total}    主题集合一致 {theme}/{total}",
            f"现场优先    参考 {len(urgent)} 条    复核前漏 {missed('基础动作')} 条    复核后漏 {missed('复核动作')} 条",
            f"逐案首接    {people('基础动作')} 条 → {people('复核动作')} 条    未计统一公告审核和后续处理",
            "动作分歧    " + ("、".join(errors) or "无"),
            f"检索基线    T 组复测主题集合完全一致 {retrieval}/{n}    不直接据此发送答复",
            "样本来自公开资料，参考动作由本项目标注。",
        ]


def run():
    args = argparse.ArgumentParser(description="演出观众留言分类。无参数回放公开样本。")
    src = args.add_mutually_exclusive_group()
    src.add_argument("--input", type=Path, help="自选 UTF-8 CSV 输入")
    src.add_argument("--text", help="单条观众留言")
    args.add_argument("--phase", choices=PHASES, help="单条留言的发生阶段，默认未知")
    args.add_argument("--output", type=Path, help="自选 CSV 结果路径")
    options = args.parse_args()
    if options.phase is not None and options.text is None:
        args.error("--phase 只用于单条留言，批量输入请填写 phase 列")
    if options.output is not None and options.input is None and options.text is None:
        args.error("--output 须配合 --input 或 --text")
    service = AudienceService()
    custom = options.input is not None or options.text is not None
    cases = service.train(persist=not custom)
    if custom:
        if options.input is not None:
            cases = CaseReader().load(options.input)
        else:
            cases = [
                dict(
                    id="M1",
                    text=options.text,
                    phase=options.phase or "未知",
                    title="单条输入",
                    group="自选",
                    confirmed="否",
                )
            ]
        preds = service.classify(cases)
        for r in preds:
            print(
                r["id"], r["tags"] or "待识别", r["action"], r["owner"], r["reason"], sep="  "
            )
            if options.text and r["similar_id"]:
                print(
                    "相似案例",
                    r["similar_id"],
                    "相似度",
                    f"{r['similarity']:.3f}",
                    "案例主题",
                    r["suggested_tags"],
                    "（供查阅）",
                )
        dest = options.output
        if dest or options.input:
            dest = dest or out / "custom.csv"
            if dest.exists() or dest.suffix.lower() != ".csv":
                raise ValueError("请为结果指定新的 CSV 文件名，避免覆盖已有数据")
            Exporter().save(preds, dest)
            print("已保存", dest.name)
        return
    preds = service.classify(cases)
    Exporter().save(preds, DISPATCH, overwrite=True)
    summary = service.evaluate(cases, preds)
    payload = [
        {**c, **p, "ref": service.labels[c["id"]]["action"]} for c, p in zip(cases, preds)
    ]
    screens(guard, summary, {"items": payload})
    print("离线页面已生成", PAGE_FILE.name)


PAGE = r"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>演出观众留言自动分类与分流</title>
<style>
*{box-sizing:border-box}
body{margin:0;color:#183331;background:#f4f5f0;font:16px/1.7 system-ui,"PingFang SC","Microsoft YaHei",sans-serif}
header{background:#0e3936;color:white}
main,.bound{max-width:1050px;margin:auto;padding:24px 28px}
h1{font-size:clamp(24px,4vw,36px);margin:4px 0;line-height:1.35}
h2{margin:0 0 15px;font-size:22px}
p{margin:8px 0}
small,.muted{color:#526960;font-size:14px}
button,input,select{font:inherit;padding:7px 13px;color:inherit;border:1px solid #b3c6bf;border-radius:7px;background:white;max-width:100%}
button,summary{cursor:pointer;font-weight:600}
button:hover{background:#ebf2ec}
button[aria-pressed=true]{background:#006653;color:white;border-color:#006653}
:focus-visible{outline:3px solid #e49220}
a{color:#006553;text-underline-offset:3px}
article,details{border:1px solid #dfe5dc;background:white;border-radius:10px;padding:18px 22px;margin:0 0 16px;overflow-wrap:anywhere}
details{margin:10px 0 0}
.row{display:flex;gap:9px;flex-wrap:wrap;align-items:center;margin:10px 0}
.stretch{flex:1;min-width:125px}
.row label{font-size:14px}
.call{padding:13px 16px;font-size:15px;margin:14px 0;border-left:4px solid #068575;background:#eaf6ef}
.tag{font-size:13px;font-weight:650;color:#006957;padding:3px 8px;border-radius:4px;background:#e6f4eb}
svg{width:100%;display:block;border-radius:8px;height:auto}
svg text{font-family:Arial,"PingFang SC","Microsoft YaHei",sans-serif}
details svg{margin-top:10px}
details svg text{font-family:Menlo,Consolas,"PingFang SC",monospace}
@media(max-width:680px){
    .bound,main,article,details{padding:12px}
    .row{gap:6px}button,select,input{font-size:15px;padding:7px 9px}
    article,details{overflow-x:auto}svg{min-width:660px}
}
</style></head><body>
<header><div class="bound"><h1>演出观众留言自动分类与分流</h1></div></header>
<main><article><h2>运行记录</h2>RESULT_HERE<details><summary>核心代码</summary>SOURCE_HERE</details></article><article><h2>分流结果</h2>
<div class="row"><input id="q" class="stretch" type="search" placeholder="搜索编号、场次或关键词" aria-label="搜索">
<select id="act" aria-label="动作"><option>全部动作</option><option>现场优先</option><option>专人跟进</option><option>统一通知</option><option>核对条件</option><option>直接告知</option></select>
<select id="kind" aria-label="主题"><option>全部主题</option><option>票务</option><option>交通</option><option>入场</option><option>退改</option><option>现场体验</option><option>权益争议</option><option>待识别</option></select><button id="diff">只看动作分歧</button><button id="clear">清空</button></div>
<div class="row"><b id="counts" class="stretch" aria-live="polite"></b><a href="CSV_HERE" download>下载全量 CSV</a></div>
<div id="rows" aria-live="polite"></div></article>
<article><h2>工时估算</h2><p class="muted">按同一场次的同一故障试算。先处置现场问题，逐人确认处理结果。</p>
<div class="row"><label>留言数 <input id="n" value="6" type="number" min="1" style="width:80px"></label><label>逐案分钟 <input id="each" value="4" type="number" min="0" style="width:80px"></label><label>统一核查分钟 <input id="fixed" value="10" type="number" min="0" style="width:80px"></label><label>逐人回访分钟 <input id="back" value="2" type="number" min="0" style="width:80px"></label></div><div id="cost" class="call"></div></article>
</main><script id="data" type="application/json">DATA_HERE</script><script>
'use strict';
const $=id=>document.getElementById(id), D=JSON.parse($('data').textContent), escapeText=x=>String(x).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
let different=false;
function draw(){
 const query=$('q').value.trim().toLowerCase();
 const items=D.items.filter(r=>(!different||r.ref!==r.action)&&($('act').value==='全部动作'||$('act').value===r.action)&&($('kind').value==='全部主题'||(r.tags||'待识别').split('+').includes($('kind').value))&&Object.values(r).join(' ').toLowerCase().includes(query));
 $('counts').textContent='显示 '+items.length+' / '+D.items.length+' 条　逐案首接 '+items.filter(r=>['专人跟进','现场优先'].includes(r.action)).length+' 条';
 $('diff').setAttribute('aria-pressed',String(different));
 $('rows').innerHTML=items.map((r,i)=>{
   const link=/^https:\/\//.test(r.source)
       ? '<a href="'+escapeText(r.source)+'" target="_blank" rel="noopener noreferrer">查看原文 ↗</a>'
       : '';
   return `<details ${i===0?'open':''}>
     <summary>${escapeText(r.id)}　${escapeText(r.title)}　
       <span class="tag">${escapeText(r.action)} · ${escapeText(r.owner)}</span>
     </summary>
     <p>${escapeText(r.text)}</p>
     <p><b>${escapeText(r.tags||'待识别')}</b>　${escapeText(r.reason)}</p>
     <small>阶段　${escapeText(r.phase)}　命中　${escapeText(r.features||'无')}　参考动作　${escapeText(r.ref)}<br>
       相似样本　${escapeText(r.similar_id||'无')}　余弦相似度　${r.similarity.toFixed(3)}　
       相似案例主题　${escapeText(r.suggested_tags||'无')}　${link}</small></details>`;
 }).join('') || '<p>没有符合当前筛选条件的记录。</p>';
}
$('q').oninput=$('act').onchange=$('kind').onchange=draw;
$('diff').onclick=()=>{different=!different;draw()};
$('clear').onclick=()=>{$('q').value='';$('act').value='全部动作';$('kind').value='全部主题';different=false;draw()};
draw();

function cost(){
 const ids=['n','each','fixed','back'];
 const [n,s,f,r]=ids.map(id=>Number($(id).value)),e=$('cost');
 if(ids.some(id=>$(id).value.trim()==='')||![n,s,f,r].every(v=>Number.isFinite(v)&&v>=0)||!Number.isInteger(n)||n<1){e.textContent='请输入正整数人数和非负分钟数。';return}
 const original=n*s,total=f+n*r,diff=original-total;
 e.textContent='逐条 '+original.toFixed(1)+' 分钟，合并后 '+total.toFixed(1)+' 分钟。'+(diff===0?'用时持平。':(diff>0?'节省 ':'增加 ')+Math.abs(diff).toFixed(1)+' 分钟。')+(s>r?' 至少 '+(Math.floor(f/(s-r))+1)+' 条同类留言才开始省时。':' 回访单价不低于逐条处理，合并无法省时。');
}
for(const id of ['n','each','fixed','back'])$(id).oninput=cost;
cost();
</script></body></html>"""

if __name__ == "__main__":
    try:
        run()
    except (OSError, ValueError, csv.Error, KeyError) as exc:
        raise SystemExit(f"处理失败：{exc}") from None
