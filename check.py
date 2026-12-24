"""用 python3 check.py 执行回归测试。"""
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from main import CaseReader, TopicModel, process, Exporter, data, guard, AudienceService, Similarity

class Replay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw=CaseReader().load(data/'cases.csv')
        cls.cases={r['id']:r for r in cls.raw}
        cls.pred={r['id']:r for r in process(cls.raw)}

    def test_nonempty(self):
        with self.assertRaises(ValueError):
            TopicModel().predict('  ')

    def test_require_columns(self):
        with TemporaryDirectory() as d:
            f=Path(d)/'invalid.csv'
            f.write_text('id,title\n1,xxx\n',encoding='utf8')
            with self.assertRaises(ValueError):
                CaseReader().load(f)

    def test_blank_and_duplicate(self):
        with TemporaryDirectory() as d:
            f=Path(d)/'blank.csv'
            for rows in ('1,A,B,C,   \n','1,A,B,C,D\n1,A,B,C,E\n'):
                f.write_text('id,group,phase,title,text\n'+rows,encoding='utf8')
                with self.assertRaises(ValueError):
                    CaseReader().load(f)

    def test_live_review(self):
        before=process(self.raw)
        after=guard(self.raw)
        edits=[r['id'] for r,p in zip(before,after) if r['action']!=p['action']]
        self.assertEqual(edits,['T01','T02'])

    def test_multitopic(self):
        self.assertEqual(set(self.pred['C03']['tags'].split('+')),{'票务','入场'})
        self.assertEqual(self.pred['C03']['owner'],'验票主管')
        self.assertIn('退改',self.pred['C04']['tags'])
        self.assertEqual(self.pred['C04']['action'],'现场优先')

    def test_disputed_update(self):
        self.assertEqual(self.pred['C21']['action'],'现场优先')
        self.assertEqual(self.pred['C02']['action'],'专人跟进')

    def test_missing_source(self):
        for update in [{'confirmed':'否'},{'source':''}]:
            row=dict(self.cases['C11'],**update)
            self.assertNotEqual(process([row])[0]['action'],'直接告知')

    def test_version_and_channel(self):
        self.assertEqual([self.pred[k]['action'] for k in ['C14','C15','C16']],
                         ['统一通知','直接告知','核对条件'])

    def test_transport(self):
        self.assertEqual(self.pred['C05']['owner'],'交通调度')
        self.assertEqual(self.pred['H02']['action'],'现场优先')
        self.assertEqual(self.pred['H01']['action'],'直接告知')

    def test_information_missing(self):
        self.assertEqual(self.pred['H03']['action'],'统一通知')
        self.assertEqual(self.pred['H04']['action'],'核对条件')
        self.assertEqual(self.pred['H05']['action'],'现场优先')

    def test_out_of_scope(self):
        item=dict(self.cases['C11'],text='未知',confirmed='否')
        result=process([item])[0]
        self.assertEqual(result['tags'],'')
        self.assertEqual(result['action'],'核对条件')

    def test_reference_columns_never_decide(self):
        row=dict(self.cases['C03'],action='直接告知',tags='交通',title='交通',group='其他',id='99')
        self.assertEqual(process([row])[0]['action'],'现场优先')

    def test_round_trip(self):
        with TemporaryDirectory() as d:
            f=Path(d)/'result.csv'
            Exporter().save(self.pred.values(),f)
            with f.open(encoding='utf-8-sig',newline='') as fp:
                out=list(csv.DictReader(fp))
            self.assertEqual(len(out),len(self.pred))
            self.assertTrue(all(all(row[k]==v for k,v in p.items()) for row,p in zip(out,self.pred.values())))

    def test_spreadsheet_text(self):
        with TemporaryDirectory() as d:
            f=Path(d)/'out.csv'
            Exporter().save([dict(self.pred['C13'],group='=2+2')],f)
            with f.open(encoding='utf-8-sig',newline='') as stream:
                self.assertEqual(next(csv.DictReader(stream))['group'],"'=2+2")

    def test_exclude_holdout(self):
        app=AudienceService()
        rows=app.train()
        self.assertEqual(len(app.model.examples),26)
        self.assertFalse(any(key.startswith('T') for key,*_ in app.model.examples))
        self.assertEqual(len(rows),31)

    def test_persistence(self):
        model=Similarity().fit(self.raw[:2],{r['id']:{'tags':'现场体验'} for r in self.raw[:2]})
        with TemporaryDirectory() as d:
            f=Path(d)/'model.json'
            model.save(f)
            self.assertEqual(Similarity.load(f).predict('遮挡'),model.predict('遮挡'))

    def test_unknown_vector(self):
        model=Similarity().fit(self.raw[:1],{'C01':{'tags':'现场体验'}})
        self.assertEqual(model.predict('???'),('',0.0,''))
        self.assertEqual(model.predict('退票',self.raw[0]['group']),('',0.0,''))

    def test_replay_consistency(self):
        app=AudienceService()
        rows=app.train()
        pred=app.classify(rows)
        self.assertEqual(sum(app.labels[r['id']]['action']==r['action'] for r in pred),29)
        self.assertEqual(sum(r['action'] in {'现场优先','专人跟进'} for r in pred),15)

    def test_required_fields(self):
        self.assertEqual(len(self.cases),31)
        self.assertTrue(all(c['source'].startswith('https://') for c in self.raw))

    def test_no_unverified_promises(self):
        r=dict(self.cases['C17'],confirmed='否')
        self.assertNotEqual(guard([r])[0]['action'],'直接告知')

if __name__=='__main__':
    unittest.main(verbosity=2)

