"""Use the built-in Maix classifier for full-body poses, wrists for a desk view."""
import sys
from collections import deque

LABELS={'Standing Up':'站立','Sitting Down':'坐下','Lying Down':'躺下','Reclining':'斜躺',
        'Both Hands Raised Horizontally':'双手平举','Both Hands Forming a Heart':'双手比心',
        'Left Hand Raised':'举左手','Right Hand Raised':'举右手','Both Hands Raised Up':'举双手',
        'To Left 1':'左手平举','To Right 1':'右手平举',"Big 'T' Shape":'大字型'}

class Activity:
    def __init__(self):
        self.recent=deque(maxlen=4)
        self.classifier=None
        self.loaded=False
        self.text='等待画面'
        self.present=False
        self._seen=0
        self._missing=0

    def classify(self, pts):
        if len(pts)!=34:
            return '关键点不足'
        def seen(i):
            return 0<pts[2*i]<640 and 0<pts[2*i+1]<480
        raised=[i for i in (9,10) if seen(i) and seen(i-4) and pts[2*i+1]+25 < pts[2*(i-4)+1]]
        if raised:
            return '举双手' if len(raised)==2 else ('举左手' if raised[0]==9 else '举右手')
        if all(seen(i) for i in (5,6,11,12,13,14,15,16)):
            try:
                if not self.loaded:
                    self.loaded=True
                    sys.path.append('/maixapp/apps/human_pose_classifier')
                    from PoseEstimation import PoseEstimation
                    self.classifier=PoseEstimation()
                if self.classifier:
                    import numpy as np
                    result=self.classifier.evaluate_pose(np.array(pts).reshape((-1,2)))
                    if result.strip():
                        return '、'.join(LABELS.get(x,x) for x in result.splitlines()[:3])
            except Exception:
                pass
        if all(seen(i) for i in (0,5,6)):
            width=abs(pts[10]-pts[12])
            if width>80 and (pts[11]+pts[13])/2-pts[1]<.18*width:
                return '头部偏低'
            return '上半身入镜，动作不确定'
        return '动作不确定'

    def update(self,people):
        if len(people)==1:
            self._missing=0
            self._seen+=1
            if self._seen>=2:
                self.present=True
        else:
            self._seen=0
            self._missing+=1
            if self._missing>=3:
                self.present=False
        if len(people)!=1:
            self.recent.clear()
            self.text='未检测到人' if not people else f'画面中有{len(people)}人'
        else:
            pose=self.classify(people[0].points)
            self.recent.append(pose)
            if self.recent.count(pose)>=2:
                self.text=pose
            elif self.text not in self.recent:
                self.text='识别中'
        return self.text
