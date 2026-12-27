from unittest import TestCase
from cutforge import story,trust,branches

class Collaboration(TestCase):
    def test_three_way_delete_conflict(self):
        paths=[]
        branches.combine({'n':{'a':1}},{'n':{}},{'n':{'a':2}},[],paths)
        self.assertEqual(paths,[['n','a']])
    def test_region_lock(self):
        doc=dict(film_version=1,intent='Shot',sources={'a':'a.png'},nodes={'k':dict(kind='moment',at=0,span=1,source='a')},edges=[])
        locked=story.change(doc,dict(op='film_lock',moment='k',author='A'),None)
        with self.assertRaises(trust.Failure):
            story.change(locked,dict(op='film_lock',moment='k',release=True,author='B'),None)
        self.assertFalse(story.change(locked,dict(op='film_lock',moment='k',release=True,author='A'),None)['settings']['film_lock'])
