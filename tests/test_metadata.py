import unittest
from fractions import Fraction
from cutforge import edit,metadata

class Markers(unittest.TestCase):
    def test_drop_and_split(self):
        tc={'xmpDM:timeFormat':'2997DropTimecode','xmpDM:timeValue':'00:01:00;02'}
        m={'xmpDM:startTimecode':tc,'xmpDM:markers':[{'xmpDM:startTime':2,'xmpDM:duration':4}]}
        metadata.check(m,Fraction(30000,1001),10)
        p=dict(frames=10,layers=[dict(id='a',duration=10,xmp=m)])
        left,right=edit.apply(p,[dict(op='split',id='a',at=3,right_id='b')])['layers']
        self.assertEqual(left['xmp']['xmpDM:markers'][0]['xmpDM:duration'],1)
        self.assertEqual(right['xmp']['xmpDM:markers'][0],{'xmpDM:startTime':0,'xmpDM:duration':3})
        tc['xmpDM:timeValue']='00:01:00;00'
        with self.assertRaises(ValueError):
            metadata.check(m,Fraction(30000,1001),10)
