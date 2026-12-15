#!/usr/bin/env python3
"""Additional project validation cohort. Keep separate from development fixtures."""
import hashlib
import json
from pathlib import Path

import eval_project_agent as evaluation


CASES = (
    ("temperature", {"weather/units.py": "def celsius(fahrenheit):\n    return (fahrenheit - 32) * 9 / 5\n"},
     "from weather.units import celsius\n",
     ["self.assertAlmostEqual(celsius(32), 0)", "self.assertAlmostEqual(celsius(212), 100)",
      "self.assertAlmostEqual(celsius(68), 20)"],
     ["assert abs(celsius(-40) + 40) < 1e-8", "assert abs(celsius(41) - 5) < 1e-8"]),
    ("suffix", {"web/paths.py": "def strip_suffix(text, suffix):\n    return text.replace(suffix, '')\n"},
     "from web.paths import strip_suffix\n",
     ["self.assertEqual(strip_suffix('abc.txt.txt', '.txt'), 'abc.txt')",
      "self.assertEqual(strip_suffix('xy-x', 'xy'), 'xy-x')",
      "self.assertEqual(strip_suffix('abc', ''), 'abc')"],
     ["assert strip_suffix('tata','ta')=='ta'", "assert strip_suffix('xo','xo')==''",
      "assert strip_suffix('a','ab')=='a'"]),
    ("dot_product", {"maths/vector.py": "def dot(xs, ys):\n    return sum(x + y for x, y in zip(xs, ys))\n"},
     "from maths.vector import dot\n",
     ["self.assertEqual(dot([1,2],[3,4]),11)", "self.assertEqual(dot([],[]),0)",
      "self.assertEqual(dot([3],[-2]),-6)"],
     ["assert dot([0,2,3],[-2,-1,2])==4", "assert dot([1,0],[0,1])==0"]),
    ("fresh_defaults", {"state/events.py": "def append_event(event, events=None):\n    if not events:\n        events = []\n    events.append(event)\n    return events\n"},
     "from state.events import append_event\n",
     ["self.assertEqual(append_event(7), [7])", "events = []\n        self.assertIs(append_event(3, events), events)",
      "self.assertEqual(append_event(2, [1]), [1,2])"],
     ["xs=[]", "assert append_event('x', xs) is xs and xs==['x']",
      "assert append_event(None)==[None]", "assert append_event(0)==[0]"]),
    ("limits", {"cache/expiry.py": "def expired(created, ttl, now):\n    return now - created > ttl\n"},
     "from cache.expiry import expired\n",
     ["self.assertTrue(expired(10,5,15))", "self.assertFalse(expired(10,5,14))",
      "self.assertTrue(expired(10,5,16))"],
     ["assert expired(0,0,0) is True", "assert expired(6,7,12.99) is False", "assert expired(4,2,6) is True"]),
    ("histogram", {"words/count.py": "def frequencies(words):\n    counts = {}\n    for word in words:\n        counts[word] = 1\n    return counts\n"},
     "from words.count import frequencies\n",
     ["self.assertEqual(frequencies(['x','y','x']), {'x':2, 'y':1})",
      "self.assertEqual(frequencies([]), {})", "self.assertEqual(frequencies(['A','a']), {'A':1,'a':1})"],
     ["assert frequencies(['z']*4)=={'z':4}", "assert frequencies(['','b',''])=={'':2,'b':1}"]),
    ("copy", {"charts/series.py": "def descending(values):\n    values.sort(reverse=True)\n    return values\n"},
     "from charts.series import descending\n",
     ["values = [3,1,2]\n        self.assertEqual(descending(values), [3,2,1])\n        self.assertEqual(values, [3,1,2])",
      "self.assertEqual(descending([]), [])"],
     ["xs=[-5,1,1,0]", "assert descending(xs)==[1,1,0,-5] and xs==[-5,1,1,0]",
      "assert descending(xs) is not xs"]),
    ("profile", {"users/id.py": "def user_id(name):\n    return name.strip().upper()\n",
                 "users/access.py": "def can_vote(age):\n    return age > 18\n"},
     "from users.id import user_id\nfrom users.access import can_vote\n",
     ["self.assertEqual(user_id(' Jo '),'jo')", "self.assertEqual(user_id('SAM'),'sam')",
      "self.assertTrue(can_vote(18))", "self.assertFalse(can_vote(17))", "self.assertTrue(can_vote(25))"],
     ["assert user_id('  Tess ')== 'tess'", "assert can_vote(19) is True and can_vote(9) is False"]),
)

if __name__ == "__main__":
    print("VALIDATION", json.dumps({"sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}), flush=True)
    evaluation.CASES = CASES
    raise SystemExit(evaluation.main())
