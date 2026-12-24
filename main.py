"""演出观众留言自动分类与分流。运行本脚本后，打开同目录中的 index.html。"""
from pathlib import Path
from html import escape
from inspect import getsourcelines
import json,sys,csv
here=Path(__file__).resolve().parent
data=here/'data'
out=here/'results'

def readcsv(f):
    with Path(f).open(encoding='utf-8-sig',newline='') as h:
        return list(csv.DictReader(h))

def writecsv(path,header,rows):
    path.parent.mkdir(exist_ok=True,parents=True)
    with path.open('w',encoding='utf-8-sig',newline='') as h:
        w=csv.writer(h)
        w.writerow(header)
        w.writerows(rows)

def view(title,lines,filename,source=False):
    """供 HTML 显示和报告导出的同一幅 SVG。文本来自当前函数源码或实时计算结果。"""
    font='Menlo,Consolas,Heiti SC,Microsoft Yahei,monospace' if source else 'PingFang SC,Heiti SC,Microsoft Yahei,sans-serif'
    width=1120
    height=86+len(lines)*33
    bg,ink,accent=('#182e3b','#f4faf9','#80dbc8') if source else ('#ebf4f1','#163e3b','#00685c')
    parts=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" xml:space="preserve">',
           f'<rect width="{width}" height="{height}" fill="{bg}"/>',
           f'<text x="24" y="39" font-family="PingFang SC,Heiti SC,sans-serif" font-size="24" fill="{accent}" font-weight="bold">{escape(title)}</text>']
    for i,line in enumerate(lines):
        parts.append(f'<text x="24" y="{80+i*33}" font-family="{font}" font-size="{21 if source else 23}" fill="{ink}">{escape(line)}</text>')
    parts.append('</svg>')
    screen=''.join(parts)
    (out/filename).write_text(screen,encoding='utf8')
    return screen

def screens(func,summary,payload):
    out.mkdir(parents=True,exist_ok=True)
    lines,start=getsourcelines(func)
    code=[f'{start+i:>3}  {s.rstrip()}' for i,s in enumerate(lines)]
    view('核心代码    /    '+func.__name__,code,'source.svg',True)
    view('运行结果    /    '+TITLE,summary,'result.svg')
    (out/'run.txt').write_text('\n'.join(summary)+'\n',encoding='utf-8')
    for item in summary:
        print(item)
    blob=json.dumps(payload,ensure_ascii=False,separators=(',',':')).replace('<',r'\u003c')
    page=PAGE.replace('DATA_HERE',blob)
    (here/'index.html').write_text(page,encoding='utf-8')
    print('离线界面已生成，可用浏览器打开 index.html。')


TITLE='演出观众留言自动分类与分流'

import re
from collections import Counter
from dataclasses import dataclass


class CaseReader:
    def load(self, path):
        rows, seen = [], set()
        with Path(path).open(encoding='utf-8-sig',newline='') as stream:
            reader=csv.DictReader(stream)
            required={'id','group','phase','title','text'}
            if not required.issubset(reader.fieldnames or []):
                raise ValueError("缺字段 "+str(required-set(reader.fieldnames or [])))
            for position,row in enumerate(reader,2):
                if None in row or any(not (row[k] or '').strip() for k in required):
                    raise ValueError(f"第{position}行字段为空或列数不符")
                item={k:(v or '').strip() for k,v in row.items()}
                if item['id'] in seen:
                    raise ValueError("重复编号 "+item['id'])
                seen.add(item['id'])
                rows.append(item)
        return rows

@dataclass
class Prediction:
    topics: list
    evidence: dict

class TopicModel:
    """四类业务主题可以同时出现。服务体验和权益问题另加标记。"""
    lexicon={
       '票务':'开票 票价 选座 余票 订票 购票失败 扣款 订单 票档 票面 持票人 错票 印制 票务 电子票 售票时间',
       '交通':'候车 公交 轨道 接驳 停车 专车 末班 尾班 巴士 轻轨 入闸 地铁 港铁 出租车 的士 改道',
       '入场':'入场 进场 检票 验票 闸机 安检 入馆 原票可用 禁带 证件',
       '退改':'退票 退还票款 退换 退款 改签 取消 延期 改期 更换场次',
       '现场体验':'遮挡 受阻 听不清 听不见 看不见 视线 调座 坏点 音响',
       '权益争议':'拒退 未获回复 宣传 退票期 维权 索赔 赔偿 投诉'
    }
    def predict(self,text):
        if not text.strip():
            raise ValueError('未输入内容')
        hits={}
        for topic,words in self.lexicon.items():
            matched=[word for word in words.split() if word in text]
            if topic=='票务' and set(matched)<={'订票','订单'} and re.search('退款|退票',text):
                continue
            if matched:
                hits[topic]=matched
        return Prediction(list(hits),hits)

@dataclass
class Routing:
    action:str
    owner:str
    reason:str

class Dispatcher:
    """动作与分类分别判断。confirmed 表示当时有效的官方材料已核实，不能从相似度推定。"""
    def decide(self,case,prediction):
        phase=case['phase']
        text=case['text']
        tags=set(prediction.topics)
        def has(pattern):
            return bool(re.search(pattern,text))
        if has('受伤|踩踏|晕倒|呼救|失联|被困'):
            return Routing('现场优先','现场应急','出现可能危及人身安全的表述，立即人工核实')
        if phase in {'开演前','开演时','检票时','演出中','散场时','散场前'}:
            if has('拒绝入场|进不去|无法入场|不能进场|验票失败|已入场|刷不出|核验失败|无法进入场馆'):
                return Routing('现场优先','验票主管','有入场障碍，先核对票证和核销时间')
            if ('交通' in tags or phase=='散场时') and has('滞留|拥堵|拥挤|停运|久候|延误|排长队|轮候.{0,6}(较长|较多)|等候.{0,5}较长') and not has('已消散|已恢复|解除拥堵'):
                return Routing('现场优先','交通调度','现场运力可能不足，先核实地点和状况')
            # 疑问或否定只影响自己的分句，不能把前面已经发生的障碍一并忽略。
            clauses=re.split('[，。！？；,!?]',text)
            if any(re.search('受阻|听不清|听不见|看不见|遮挡|没声音',part)
                   and not re.search('是否|会不会|有没有|已解决|没有遮挡|未受阻',part)
                   for part in clauses):
                return Routing('现场优先','场务','仍有补救机会，核验区域并追踪处理效果')
        if phase=='散场后' or '权益争议' in tags or has('拒绝|不同意|没到账|未到账|更换场次|补偿'):
            return Routing('专人跟进','售后负责人','涉及个案或争议，保留同一责任人')
        if has('未定|另行|待定|稍后.{0,3}公布|尚待通知|批量|印制|印错'):
            return Routing('统一通知','公告审核人','批次问题或方案待定，合并核实后统一发布')
        if has('网上|线上|网购') and has('柜台|购票点|门市|线下') and '退改' in tags:
            return Routing('核对条件','信息补充','并列显示两种渠道，未确认渠道前不选择个人退款路径')
        if has('方式不同|分别办理|未前往|视情况|渠道不明|尚未确认'):
            return Routing('核对条件','信息补充','只补充缺失的渠道、场次或适用条件')
        verified=case.get('confirmed','')=='是'
        if verified and case.get('source','').startswith('https://') and phase in {'公告期','散场前','开演前'}:
            if '交通' in tags or has('原票可用|线上平台|现场交易|原路退|持完整门票|办理期限'):
                return Routing('直接告知','公告查询','仅展示经核实的对应公告，不推断个人资格或到账结果')
        return Routing('核对条件','信息补充','缺少适用信息或依据，列出尚需核实的条件')

class Exporter:
    fields=['id','tags','action','owner','reason','features','group','source','similar_id','similarity','suggested_tags']
    def save(self,rows,path):
        def safe(v):
            return "'"+v if v.lstrip().startswith(('=','+','-','@')) else v
        with Path(path).open('w',encoding='utf-8-sig',newline='') as stream:
            writer=csv.DictWriter(stream,fieldnames=self.fields)
            writer.writeheader()
            for r in rows:
                writer.writerow({k:safe(str(r.get(k,''))) for k in self.fields})

def process(cases):
    model,dispatcher=TopicModel(),Dispatcher()
    result=[]
    for c in cases:
        p=model.predict(c['text'])
        action=dispatcher.decide(c,p)
        result.append(dict(id=c['id'],tags='+'.join(p.topics),action=action.action,owner=action.owner,
                     reason=action.reason,features='、'.join(w for words in p.evidence.values() for w in words),
                     group=c['group'],source=c.get('source','')))
    return result

def guard(cases):
    results=process(cases)
    live={'检票时','开演时','演出中','散场时'}
    for case,row in zip(cases,results):
        if case['phase'] in live and row['action']=='核对条件':
            row['action']='现场优先'
            row['owner']='现场值班'
            row['reason']='信息不全，先交值班人员核实。'
    return results



from math import sqrt,log
import argparse

class Similarity:
    """用单字、相邻双字做 TF-IDF 最近邻检索。相似案例仅供参考，不替代现场判断。"""
    @staticmethod
    def terms(text):
        words=re.findall(r'[一-鿿a-z0-9]+',text.lower())
        return Counter(w[i:i+n] for w in words for n in (1,2) for i in range(len(w)-n+1))

    def vector(self,text):
        vec={t:(1+log(v))*self.weights[t] for t,v in self.terms(text).items() if t in self.weights}
        length=sqrt(sum(value**2 for value in vec.values())) or 1
        return {t:v/length for t,v in vec.items()}

    def fit(self,rows,labels):
        df=Counter()
        for row in rows:
            df.update(self.terms(row['text']).keys())
        self.weights={t:1+log((1+len(rows))/(1+v)) for t,v in df.items()}
        self.examples=[(r['id'],r['group'],self.vector(r['text']),labels[r['id']]['tags']) for r in rows]
        return self

    def predict(self,text,exclude=None):
        v=self.vector(text)
        top=('',0.0,'')
        for key,group,features,tags in self.examples:
            if group==exclude:
                continue
            score=sum(value*features.get(word,0) for word,value in v.items())
            if score>top[1]:
                top=(key,round(score,8),tags)
        return top

    def save(self,path):
        path.write_text(json.dumps(self.__dict__,ensure_ascii=False),encoding='utf8')

    @classmethod
    def load(cls,path):
        model=cls()
        raw=json.loads(path.read_text(encoding='utf8'))
        model.weights=raw['weights']
        model.examples=raw['examples']
        return model

class AudienceService:
    def train(self):
        rows=CaseReader().load(data/'cases.csv')
        labels={r['id']:r for r in readcsv(data/'labels.csv')}
        dev=[r for r in rows if r['id'].startswith(('C','H'))]
        if len(dev)!=26 or len({r['group'] for r in dev})!=20:
            raise ValueError('开发样本缺失')
        model=Similarity().fit(dev,labels)
        out.mkdir(exist_ok=True)
        model.save(out/'model.json')
        self.model=Similarity.load(out/'model.json')
        self.labels=labels
        return rows

    def classify(self,rows):
        result=guard(rows)
        for c,r in zip(rows,result):
            k,score,tags=self.model.predict(c['text'],c['group'])
            r['similar_id']=k
            r['similarity']=score
            r['suggested_tags']=tags
        return result

    def evaluate(self,rows,pred):
        fixed=process(rows)
        report=[]
        for c,p,original in zip(rows,pred,fixed):
            ref=self.labels[c['id']]
            group='测试' if c['id'].startswith('T') else '开发'
            report.append([c['id'],group,ref['tags'],p['tags'],ref['action'],original['action'],
                           p['action'],p['owner'],p['similar_id'],p['similarity'],p['suggested_tags']])
        writecsv(out/'evaluation.csv',['编号','组别','参考主题','规则主题','参考动作','原动作','复核动作',
                                       '负责人','相似编号','余弦相似度','相似主题'],report)
        # 仅 T 组未参与模型拟合，程序以事件分组排除同组候选。
        testing=[r for r in report if r[1]=='测试']
        baseline=sum(set(r[2].split('+'))==set(r[-1].split('+')) for r in testing)
        equal=sum(r[4]==r[6] for r in report)
        theme=sum(set(r[2].split('+'))==set(r[3].split('+')) for r in report)
        urgent=[r for r in report if r[4]=='现场优先']
        people=lambda k:sum(r[k] in ('专人跟进','现场优先') for r in report)
        mode=lambda k:sum(r[k]==r[4] for r in testing)
        summary=[
            f'公开材料摘要    {len(report)} 条    开发 {len(report)-len(testing)} 条    另取测试 {len(testing)} 条',
            f'固定规则    另取测试中动作一致 {mode(5)}/{len(testing)}    加入值班复核后 {mode(6)}/{len(testing)}',
            f'全部复测    动作一致 {equal}/{len(report)}    主题集合一致 {theme}/{len(report)}',
            f'现场优先    参考 {len(urgent)} 条    复核前漏 {sum(r[5]!=r[4] for r in urgent)} 条    复核后漏 {sum(r[6]!=r[4] for r in urgent)} 条',
            f'逐案首接    {people(5)} 条 → {people(6)} 条    未计统一公告审核和后续处理',
            '动作分歧    '+'、'.join(r[0] for r in report if r[4]!=r[6]),
            f'检索基线    另取测试主题集合完全一致 {baseline}/{len(testing)}    不直接据此发送答复',
            '每条输出含责任人、命中词、判断理由和公开出处。']
        return summary

def run():
    args=argparse.ArgumentParser(description='演出观众留言分类。无参数回放公开样本。')
    src=args.add_mutually_exclusive_group()
    src.add_argument('--input',type=Path,help='自选 UTF-8 CSV 输入')
    src.add_argument('--text',help='单条观众留言')
    args.add_argument('--phase',default='未知',help='例如检票时、演出中、散场时、公告期')
    args.add_argument('--output',type=Path,help='自选 CSV 结果路径')
    options=args.parse_args()
    service=AudienceService()
    cases=service.train()
    if options.input is not None or options.text is not None:
        if options.input is not None:
            cases=CaseReader().load(options.input)
        else:
            cases=[dict(id='M1',text=options.text,phase=options.phase,title='单条输入',group='自选',confirmed='否')]
        preds=service.classify(cases)
        for r in preds:
            print(r['id'],r['tags'] or '待识别',r['action'],r['owner'],r['reason'],sep='  ')
        dest=options.output
        if dest or options.input:
            dest=dest or out/'custom.csv'
            if dest.exists() or dest.suffix.lower()!='.csv':
                raise ValueError('请为结果指定新的 CSV 文件名，避免覆盖已有数据')
            Exporter().save(preds,dest)
            print('已保存',dest.name)
        return
    if options.output:
        args.error('--output 须配合 --input 或 --text')
    preds=service.classify(cases)
    Exporter().save(preds,out/'dispatch.csv')
    summary=service.evaluate(cases,preds)
    payload=[dict(c,**{k:v for k,v in p.items() if k not in c},ref=service.labels[c['id']]['action']) for c,p in zip(cases,preds)]
    screens(guard,summary,{'items':payload})



PAGE = r"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>演出观众留言自动分类与分流</title><style>
*{box-sizing:border-box}body{margin:0;color:#183331;background:#f4f5f0;font:16px/1.7 system-ui,"PingFang SC","Microsoft Yahei",sans-serif}header{background:#0e3936;color:white}main,.bound{max-width:1050px;margin:auto;padding:24px 28px}header .bound{padding-top:32px;padding-bottom:24px}header p{color:#d0e5dc;margin:5px 0}
h1{font-size:clamp(26px,4vw,39px);margin:4px 0 7px;line-height:1.35;letter-spacing:.02em}h2{margin:0 0 15px;font-size:24px}h3{font-size:18px;margin:18px 0 8px}p{margin:8px 0}small,.muted{color:#526960;font-size:14px}.k{color:#ffcf85;font-size:13px;letter-spacing:.09em;font-weight:700}
nav{background:white;border-bottom:1px solid #dde1db}nav .bound{display:flex;gap:5px;padding-top:9px;padding-bottom:9px;overflow:auto}
button,input,select{font:inherit;padding:7px 13px;color:inherit;border:1px solid #b3c6bf;border-radius:7px;background:white;max-width:100%}input[type=range]{padding:0;accent-color:#006a5c;flex-grow:1;min-width:70px}
button{cursor:pointer;font-weight:600;white-space:nowrap}button:hover{background:#ebf2ec}button:disabled{opacity:.55;cursor:default}nav button{border:0}button[aria-pressed=true],button.go{background:#006653;color:white;border-color:#006653}button:focus-visible,input:focus-visible,select:focus-visible{outline:3px solid #e49220}a{color:#006553;text-underline-offset:3px}
article,details{border:1px solid #dfe5dc;background:white;border-radius:13px;padding:22px 25px;margin:0 0 16px;overflow-wrap:anywhere}summary{cursor:pointer;font-weight:650}.tab[hidden]{display:none}table{width:100%;border-collapse:collapse;font-size:15px;text-align:left}th,td{padding:10px 9px;border-bottom:1px solid #e0e5de;vertical-align:top}th{background:#eef3ed;color:#34554b}td:first-child{font-weight:600}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}.row{display:flex;gap:9px;flex-wrap:wrap;align-items:center;margin:10px 0}.stretch{flex:1;min-width:125px}.row label{font-size:14px}.call,.feedback{padding:13px 16px;font-size:15px;margin:14px 0;border-left:4px solid #068575;background:#eaf6ef}.feedback:empty{display:none}.warn{background:#fdf2e0;border-color:#d38327}.tag{font-size:13px;font-weight:650;color:#006957;padding:3px 8px;border-radius:4px;background:#e6f4eb}.num{font-size:24px;line-height:1.5;font-weight:700;color:#006653}.label{font-size:14px;color:#536761}.metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:12px 0}.metrics>div{background:#f0f5ef;border-radius:8px;padding:12px}
code,pre{background:#eef2ee;color:#16433e;font-family:ui-monospace,monospace;border-radius:6px;font-size:14px}code{padding:2px 5px}pre{padding:14px;overflow-wrap:anywhere;white-space:pre-wrap}.scroll{overflow:auto}.cell{display:inline-flex;align-items:center;justify-content:center;border:1px solid #a4c3b3;border-radius:7px;background:#eff7f5;min-width:42px;padding:7px 10px;font-weight:600;gap:5px}.cell em{font-size:11px;color:#6b7c74;font-weight:400}.list{display:flex;flex-wrap:wrap;gap:5px;margin:8px 0}.big{font-size:19px;font-weight:550}#splot{width:100%;height:180px;border-bottom:1px solid #adcabc;background:linear-gradient(#f3f6f1 1px,transparent 1px);background-size:100% 25%}.diagram{display:block;width:100%;max-height:185px;margin:auto}#chat{max-height:325px;overflow:auto}#chat div{padding:8px 0;border-bottom:1px solid #e0e5dd}ul,ol{padding-left:22px}li{margin:5px 0}footer{font-size:13px;color:#63766e;padding:16px 0 35px}.check label{display:block;cursor:pointer;margin:8px 0}.check input{accent-color:#006653}#qtext{min-height:55px}
@media(max-width:680px){.bound,main{padding:15px 12px}article,details{padding:16px 14px}.grid{grid-template-columns:1fr;gap:0}.metrics{grid-template-columns:1fr 1fr}.row{gap:6px}button,select,input{font-size:15px;padding:7px 9px}h2{font-size:21px}th,td{padding:9px 6px;font-size:14px}.scroll table{min-width:520px}}
@media print{.tab[hidden]{display:block}nav,button,footer{display:none}article,details{break-inside:avoid}header,body{color:black;background:white}header p,.k{color:black}}
img{width:100%;display:block;border-radius:8px;height:auto} details{margin-top:10px} </style>
<header><div class="bound"><div class="k">PYTHON　/　离线演示</div><h1>演出观众留言自动分类与分流</h1><p>公开案例回放　/　主题识别、首接分流与工时测算</p></div></header>
<main><article><h2>运行记录</h2><img alt="本次运行结果" src="results/result.svg"><details><summary>核心代码</summary><img src="results/source.svg" alt="核心代码"></details></article><article><h2>按首个动作查看</h2>
<div class="row"><input id="q" class="stretch" type="search" placeholder="搜场次、摘要、负责人或命中词" aria-label="搜索">
<select id="act" aria-label="动作"><option>全部动作</option><option>现场优先</option><option>专人跟进</option><option>统一通知</option><option>核对条件</option><option>直接告知</option></select>
<select id="kind" aria-label="主题"><option>全部主题</option><option>票务</option><option>交通</option><option>入场</option><option>退改</option><option>现场体验</option><option>权益争议</option><option>待识别</option></select><button id="diff">只看动作分歧</button><button id="clear">清空</button></div>
<div class="row"><b id="counts" class="stretch"></b><a href="results/dispatch.csv" download>下载全量 CSV</a></div>
<div id="rows"></div></article>
<article><h2>核实信息与协调人力</h2><p>需立即补救的事项先交现场。其他问题分别判断场次、票种与购票渠道。同一场次、同一区域的同类问题可以统一查因，观众是否已获解决仍需分别确认。此处仅测算假设工时。</p>
<div class="row"><label>留言数 <input id="n" value="6" type="number" min="1" style="width:80px"></label><label>逐案分钟 <input id="each" value="4" type="number" min="0" style="width:80px"></label><label>统一核查分钟 <input id="fixed" value="10" type="number" min="0" style="width:80px"></label><label>逐人回访分钟 <input id="back" value="2" type="number" min="0" style="width:80px"></label></div><div id="cost" class="call"></div></article>
<footer>数据留在本机。公开案例仅用于回放当时场景，程序不连接票务系统。</footer></main><script id="data" type="application/json">DATA_HERE</script><script>
'use strict';
const $=id=>document.getElementById(id), D=JSON.parse($('data').textContent), escapeText=x=>String(x).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const each=(q,f)=>Array.from(document.querySelectorAll(q)).forEach(f);
let different=false;
function draw(){
 const query=$('q').value.trim().toLowerCase();
 const items=D.items.filter(r=>(!different||r.ref!==r.action)&&($('act').value==='全部动作'||$('act').value===r.action)&&($('kind').value==='全部主题'||(r.tags||'待识别').split('+').includes($('kind').value))&&Object.values(r).join(' ').toLowerCase().includes(query));
 $('counts').textContent='显示 '+items.length+' / '+D.items.length+' 条　逐案首接 '+items.filter(r=>['专人跟进','现场优先'].includes(r.action)).length+' 条';
 $('diff').setAttribute('aria-pressed',String(different));
 $('rows').innerHTML=items.map((r,i)=>'<details '+(i===0?'open':'')+'><summary>'+escapeText(r.id)+'　'+escapeText(r.title)+'　<span class="tag">'+r.action+' · '+r.owner+'</span></summary><p>'+escapeText(r.text)+'</p><p><b>'+(r.tags||'待识别')+'</b>　'+escapeText(r.reason)+'</p><small>阶段　'+escapeText(r.phase)+'　命中　'+escapeText(r.features||'无')+'　参考动作　'+r.ref+'<br>相似样本　'+r.similar_id+'　余弦相似度　'+r.similarity.toFixed(3)+'　<a href="'+escapeText(r.source)+'" target="_blank" rel="noopener noreferrer">公开出处 ↗</a></small></details>').join('')||'<p>没有符合当前筛选条件的记录。</p>';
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
</script></html>"""

if __name__=="__main__":
    run()
