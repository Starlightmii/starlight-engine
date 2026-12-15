#!/usr/bin/env python3
"""Frozen eight-project holdout for the focused repair strategy.

No expected repair source is provided to the agent. Hidden behavioral
assertions are executed after the ordinary test oracle, in isolation.
"""
import hashlib,json,os
from pathlib import Path
import eval_project_agent as E

CASES=(
    ("page_rounding",{"catalog/pagination.py":"def page_count(items, size):\n    return items // size\n"},
     "from catalog.pagination import page_count\n",
     ["self.assertEqual(page_count(21, 10), 3)","self.assertEqual(page_count(20, 10), 2)","self.assertEqual(page_count(0, 10), 0)"],
     ["assert page_count(1, 100)==1","assert page_count(999,100)==10","assert page_count(101,1)==101"]),
    ("integer_parser",{"importer/numbers.py":"def parse_int(value, fallback=0):\n    return int(value)\n"},
     "from importer.numbers import parse_int\n",
     ["self.assertEqual(parse_int(' 42 '), 42)","self.assertEqual(parse_int('invalid', -1), -1)","self.assertEqual(parse_int(''), 0)"],
     ["assert parse_int(None,99)==99","assert parse_int('-8')==-8","assert parse_int('3.5',7)==7"]),
    ("range_intersection",{"schedule/intervals.py":"def overlaps(a_start, a_end, b_start, b_end):\n    return a_start <= b_end and b_start <= a_end\n"},
     "from schedule.intervals import overlaps\n",
     ["self.assertFalse(overlaps(1, 5, 5, 9))","self.assertTrue(overlaps(1, 5, 3, 7))","self.assertFalse(overlaps(9, 11, 1, 4))"],
     ["assert overlaps(3,4,1,9) is True","assert overlaps(8,12,4,8) is False","assert overlaps(-4,-1,-3,2) is True"]),
    ("grouped_totals",{"ledger/summary.py":"def totals(records):\n    result = {}\n    for category, amount in records:\n        result[category] = amount\n    return result\n"},
     "from ledger.summary import totals\n",
     ["self.assertEqual(totals([('food', 5), ('food', 7), ('rent', 20)]), {'food': 12, 'rent': 20})","self.assertEqual(totals([]), {})","self.assertEqual(totals([('a', 3), ('b', 9)]), {'a': 3, 'b': 9})"],
     ["assert totals([('a',10),('a',-4),('b',0),('a',3)])=={'a':9,'b':0}","assert totals([('z',1),('z',2),('z',3)])=={'z':6}"]),
    ("queue_order",{"dispatch/queue.py":"class TicketQueue:\n    def __init__(self, values):\n        self.values = list(values)\n\n    def take(self):\n        if not self.values:\n            return None\n        return self.values.pop()\n"},
     "from dispatch.queue import TicketQueue\n",
     ["self.assertEqual(TicketQueue(['first', 'second']).take(), 'first')","self.assertIsNone(TicketQueue([]).take())"],
     ["original=['x','y','z']","q=TicketQueue(original)","assert [q.take(),q.take(),q.take(),q.take()]==['x','y','z',None]","assert original==['x','y','z']"]),
    ("clock_duration",{"clock/parser.py":"def seconds(value):\n    minutes, seconds = value.split(':')\n    return int(minutes) + int(seconds) * 60\n"},
     "from clock.parser import seconds\n",
     ["self.assertEqual(seconds('02:30'), 150)","self.assertEqual(seconds('00:45'), 45)","self.assertEqual(seconds('01:00'), 60)"],
     ["assert seconds('12:05')==725","assert seconds('00:00')==0","assert seconds('99:59')==5999"]),
    ("two_module_report",{"reporting/units.py":"def megabytes(byte_count):\n    return byte_count / 1024\n",
                          "reporting/labels.py":"def label(name):\n    return name.strip().lower().replace(' ', '_')\n"},
     "from reporting.units import megabytes\nfrom reporting.labels import label\n",
     ["self.assertAlmostEqual(megabytes(1048576), 1.0)","self.assertAlmostEqual(megabytes(524288), .5)","self.assertEqual(label(' Sales Report '), 'sales-report')","self.assertEqual(label('API'), 'api')"],
     ["assert megabytes(0)==0","assert megabytes(3145728)==3","assert label('Red Blue Green')=='red-blue-green'","assert label('')==''"]),
    ("bounds_validation",{"config/limits.py":"def valid_port(port):\n    return isinstance(port, int) and 0 <= port < 65535\n"},
     "from config.limits import valid_port\n",
     ["self.assertFalse(valid_port(0))","self.assertTrue(valid_port(65535))","self.assertFalse(valid_port(65536))","self.assertTrue(valid_port(8080))","self.assertFalse(valid_port(True))"],
     ["assert valid_port(1) is True","assert valid_port(-1) is False","assert valid_port('8080') is False","assert valid_port(False) is False"])
)

if __name__=="__main__":
    print("FROZEN_HOLDOUT",json.dumps({"source_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                                      "cases":[c[0] for c in CASES],"focused_flag":os.getenv("STARLIGHT_EXPERIMENTAL_FOCUSED_REPAIR")}),flush=True)
    E.CASES=CASES
    raise SystemExit(E.main())
