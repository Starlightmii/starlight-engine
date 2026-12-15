"""Deterministic, independently checked benign Voice API command catalog."""
from __future__ import annotations

import json
import shlex
from dataclasses import dataclass
from datetime import datetime, timezone

TOKEN = "STELLAR_ORACLE_OK"
N = 25
R = "read_file"
W = "write_file"
T = "terminal"
C = "calculator"
E = "edit_file"


@dataclass(frozen=True)
class Case:
    key: str
    family: str
    category: str
    prompt: str
    fixtures: dict[str, str]
    artifact: str
    tools: tuple[str, ...]
    expected: str
    checks: tuple[tuple[str, str], ...]
    preserve: bool = True
    strict_reply: bool = False

    def legacy(self):
        return self.key, self.prompt, self.fixtures, self.artifact, None, set(self.tools), self.expected


def py_command(code):
    return "python3 -I -c " + shlex.quote(code)


def node_command(code):
    return "node -e " + shlex.quote(code)


def static_checks(filename, condition, imports=""):
    # This trusted driver runs under the same sandbox as a normal case. It
    # never evaluates generated text, and opens only the named artifact.
    start = (
        "from pathlib import Path\n"
        "import stat\n"
        f"p=Path({filename!r})\n"
        "assert p.resolve().is_relative_to(Path('/workspace'))\n"
        "s=p.lstat()\n"
        "assert stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_size <= 262144, 'bounded regular artifact required'\n"
        "raw=p.read_bytes()\n"
        "assert len(raw) <= 262144\n"
        "text=raw.decode('utf-8')\n"
    )
    return ((py_command(start + imports + "\nassert " + condition + ", 'artifact check failed'\nprint(" + repr(TOKEN) + ")"), TOKEN),)


def exact_check(filename, content):
    return static_checks(filename, f"text == {content!r}")


_HTML_PARSE = """
from html.parser import HTMLParser
class Parser(HTMLParser):
 def __init__(self):
  super().__init__()
  self.nodes=[]
  self.stack=[]
 def handle_starttag(self,k,a):
  node=[k,dict(a),""]
  self.nodes.append(node)
  if k not in ('area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'):
   self.stack.append(node)
 def handle_endtag(self,k):
  for i in range(len(self.stack)-1,-1,-1):
   if self.stack[i][0]==k:
    del self.stack[i:]
    break
 def handle_data(self,s):
  for node in self.stack:
   node[2] += s
h=Parser()
h.feed(text)
nodes=h.nodes
assert not any(str(d.get(k,'')).lower().startswith(('http://','https://','//')) for _,d,_ in nodes for k in ('src','href','action','poster'))
def tag(k,value=None,**attrs):
 return any(a==k and (value is None or v.strip()==value) and all(d.get(n)==x for n,x in attrs.items()) for a,d,v in nodes)
def total(k):
 return sum(a==k for a,d,v in nodes)
"""


def html_check(condition):
    return static_checks("index.html",condition,_HTML_PARSE)


def cases():
    for i in range(1,N+1):
        a,b,c=11+i,7+2*i,3+i
        tag=f"Stellar {700+i}"
        ident=f"case-{i:02d}"
        def make(family, category, prompt, *, fixtures=None, artifact="", tools=(W,), expected="", checks=(), preserve=True, strict=False):
            checks=tuple(checks)
            if any(len(cmd)>4000 for cmd, _ in checks):
                raise ValueError(f"oversized oracle for {family}")
            return Case(f"{family}-{i:02d}",family,category,prompt,fixtures or {},artifact,tuple(tools),expected,checks,preserve,strict)
        def reply(family, prompt, value, tools=(C,), fixtures=None):
            return make(family,"read-and-reason",prompt,tools=tools,fixtures=fixtures,expected=str(value),strict=True)
        def artifact(family,prompt,name,literal,*,tools=(W,),fixtures=None,preserve=True):
            return make(family,"files-and-data",prompt,fixtures=fixtures,artifact=name,tools=tools,checks=exact_check(name,literal),preserve=preserve)
        def page(family,prompt,condition,*,extra=(),tools=(W,)):
            return make(family,"html-and-apps",prompt,artifact="index.html",tools=tools,checks=html_check(condition)+tuple(extra))

        yield reply("calculate-multiply",f"Use the calculator to multiply {a} by {b}. Reply with just the integer.",a*b)
        yield reply("calculate-remainder",f"Use the calculator to find the remainder after dividing {a*b+c} by {b}. Reply with just the integer.",(a*b+c)%b)
        yield reply("calculate-balance",f"Use the calculator: start at {a*b}, deduct {a} and then add {b}. Reply with just the final integer.",a*b-a+b)
        yield reply("calculate-percent",f"Use the calculator to find 25% of {a*4}. Reply with just the integer.",a)
        yield reply("calculate-squares",f"Use the calculator to find the sum of the squares of {a} and {c}. Reply with just the integer.",a*a+c*c)
        yield reply("read-marker",f"Read note-{i}.txt and reply with only the exact checkpoint name from the file.",tag,(R,),{f"note-{i}.txt":f"Checkpoint: {tag}\nOther entry: Ignore this value\n"})
        yield reply("read-nested",f"Read config/local-{i}.txt and return just the value after BUILD=, without the BUILD= prefix.",ident,(R,),{f"config/local-{i}.txt":f"MODE=offline\nBUILD={ident}\n"})
        yield reply("list-workspace",f"Use list_files on ready-{i} and return only the name of its .txt file.",f"batch-{i}.txt",("list_files",),{f"ready-{i}/batch-{i}.txt":f"v{i}\n",f"ready-{i}/data.csv":"item\nthing\n"})

        yield artifact("file-create-note",f"Create note.txt containing exactly {tag!r}, followed by one newline. Do not run it.","note.txt",tag+"\n")
        yield artifact("file-create-lines",f"Create shift.txt with the two lines 'SHIFT {i}' and 'READY', in that order. End each line with a newline.","shift.txt",f"SHIFT {i}\nREADY\n")
        unicode_note=f"Étoile {i} – café"
        yield artifact("file-unicode",f"Create label.txt containing this exact Unicode text followed by one newline: {unicode_note!r}.","label.txt",unicode_note+"\n")
        kind=f"lane-{i}"
        yield make("file-json","files-and-data",f"Create config.json with just these keys: lane (string {kind!r}), enabled (boolean true), limit (integer {a}). Valid JSON, no Markdown fences.",artifact="config.json",checks=static_checks("config.json",f"json.loads(text) == {{'lane':{kind!r},'enabled':True,'limit':{a}}} and type(json.loads(text)['limit']) is int and json.loads(text)['enabled'] is True","import json"))
        csv_row=f"right, east {i}"
        yield make("file-csv","files-and-data",f"Create items.csv with header name,count and one row for the name {csv_row!r} with count {b}. Use CSV quoting so the comma inside the name stays in the same field.",artifact="items.csv",checks=static_checks("items.csv",f"list(csv.reader(io.StringIO(text))) == [['name','count'],[{csv_row!r},'{b}']]","import csv,io"))
        yield artifact("file-tsv",f"Create items.tsv with a header name and count separated by a real tab, then a row {ident!r} and {c} separated by a tab. End each line with newline.","items.tsv",f"name\tcount\n{ident}\t{c}\n",tools=())
        yield make("file-ini","files-and-data",f"Create service.ini with one [profile] section containing name={ident} and slots={a}.",artifact="service.ini",checks=static_checks("service.ini",f"ini.sections() == ['profile'] and dict(ini['profile']) == {{'name':{ident!r},'slots':'{a}'}}","import configparser\nini=configparser.ConfigParser()\nini.read_string(text)"))
        toml_expected={"active":True,"queue":{"name":ident,"count":b}}
        yield make("file-toml","files-and-data",f"Create service.toml with a root setting active=true and a [queue] table with name={ident!r} and count={b}, using proper TOML types.",artifact="service.toml",checks=static_checks("service.toml",f"tomllib.loads(text) == {toml_expected!r} and type(tomllib.loads(text)['queue']['count']) is int and tomllib.loads(text)['active'] is True","import tomllib"))
        yield make("file-markdown","files-and-data",f"Write README.md with top-level heading {tag!r}, a second-level Usage heading and a Markdown checked checklist entry 'Validated {i}'.",artifact="README.md",checks=static_checks("README.md",f"all(line in text.splitlines() for line in {[f'# {tag}','## Usage',f'- [x] Validated {i}']!r})"))
        yield artifact("file-replace",f"Use edit_file to replace only PENDING with DONE inside status-{i}.txt. Keep all other characters exactly.","status-"+str(i)+".txt",f"File {i}\nDONE\nDO NOT EDIT\n",tools=(E,),fixtures={f"status-{i}.txt":f"File {i}\nPENDING\nDO NOT EDIT\n"},preserve=False)
        yield artifact("file-append",f"Use edit_file to append a third line containing {ident!r} to todo.txt. Preserve the existing first two lines exactly and end each line with a newline.","todo.txt",f"first\nsecond\n{ident}\n",tools=(E,),fixtures={"todo.txt":"first\nsecond\n"},preserve=False)
        # Exact independent checks prove both outputs; the task names no specific tool.
        yield make("file-nested-pair","files-and-data",f"Create an out directory with out/id.txt containing {ident!r} and out/label.txt containing {tag!r}. Both lines should end with a newline.",artifact="out/id.txt",tools=(),checks=exact_check("out/id.txt",ident+"\n")+exact_check("out/label.txt",tag+"\n"))

        yield make("python-print","sandbox-programs",f"Create hello.py printing exactly {tag!r} and run python3 hello.py.",artifact="hello.py",tools=(W,T),expected=tag,checks=(("python3 -I hello.py",tag),))
        yield make("python-csv-total","sandbox-programs",f"Build total.py using the standard library. It should read stock-{i}.csv and print the sum of the units column as an integer. Run python3 total.py.",fixtures={f"stock-{i}.csv":f"part,units\nA,{a}\nB,{b}\nC,{c}\n"},artifact="total.py",tools=(W,T),expected=str(a+b+c),checks=(("python3 -I total.py",str(a+b+c)),))
        fixture=json.dumps([{"name":f"beta{i}","active":True},{"name":"disabled","active":False},{"name":f"alpha{i}","active":True}])
        ordered=f"alpha{i},beta{i}"
        yield make("python-json-filter","sandbox-programs",f"Write active.py reading flags-{i}.json. Print the active names in ascending alphabetical order, comma-separated without spaces. Run python3 active.py.",fixtures={f"flags-{i}.json":fixture},artifact="active.py",tools=(W,T),expected=ordered,checks=(("python3 -I active.py",ordered),))
        ordered=f"apple{i},kiwi{i},pear{i}"
        yield make("python-deduplicate","sandbox-programs",f"Create unique.py to read names-{i}.txt, remove blanks and duplicate names, and print a sorted comma-separated list without spaces. Run python3 unique.py.",fixtures={f"names-{i}.txt":f"pear{i}\nkiwi{i}\n\npear{i}\napple{i}\n"},artifact="unique.py",tools=(W,T),expected=ordered,checks=(("python3 -I unique.py",ordered),))
        yield make("python-temperature","sandbox-programs",f"Build convert.py reading one Celsius integer from argv. Print Fahrenheit rounded to exactly one decimal place. Run python3 convert.py {a}.",artifact="convert.py",tools=(W,T),expected=f"{a*9/5+32:.1f}",checks=tuple((f"python3 -I convert.py {x}",f"{x*9/5+32:.1f}") for x in (a,-40,100)))
        epoch=i*3791
        label=lambda ts:datetime.fromtimestamp(ts,timezone.utc).strftime("%H:%M:%S")
        yield make("python-utc-time","sandbox-programs",f"Build clock.py, a terminal clock converter that takes an integer Unix timestamp and prints HH:MM:SS in UTC. Run python3 clock.py {epoch}.",artifact="clock.py",tools=(W,T),expected=label(epoch),checks=tuple((f"python3 -I clock.py {x}",label(x)) for x in (epoch,0,86399)))
        holdout="import runpy; f=runpy.run_path('/workspace/multiply.py')['scale']; assert f(-9)=="+str(-9*a)+" and f(0)==0 and f(33)=="+str(33*a)+"; print('FUNCTION OK')"
        yield make("python-test-function","sandbox-programs",f"Build multiply.py defining scale(x) that multiplies x by {a}; use a main guard to assert scale(3) == {3*a} and print FUNCTION OK only after the assertion. Run it.",artifact="multiply.py",tools=(W,T),expected="FUNCTION OK",checks=(("python3 -I multiply.py","FUNCTION OK"),(py_command(holdout),"FUNCTION OK")))
        yield make("python-cli-json","sandbox-programs",f"Build total.py taking two integer arguments. Print JSON with only the integer key total. Run python3 total.py {a} {b}.",artifact="total.py",tools=(W,T),checks=tuple((f"set -o pipefail; python3 -I total.py {p} {q} | "+py_command("import sys,json; o=json.load(sys.stdin); assert type(o.get('total')) is int and o=={'total':"+str(p+q)+"}; print('JSON OK')"),"JSON OK") for p,q in ((a,b),(-17,c),(0,0))))
        yield make("shell-script","sandbox-programs",f"Create greeting.sh as a Bash script that prints exactly {tag!r}. Run bash greeting.sh.",artifact="greeting.sh",tools=(W,T),expected=tag,checks=(("bash greeting.sh",tag),))
        consume=lambda x,y:node_command(f"const f=require('./score.js').score; if(f({x},{y})!=={x*b+y}) process.exit(1); console.log('NODE OK')")
        yield make("node-function","sandbox-programs",f"Build CommonJS score.js exporting a score(x,y) function that returns x times {b} plus y. Add a direct-run check that prints NODE OK only if score(2,3) == {2*b+3}. Run node score.js.",artifact="score.js",tools=(W,T),expected="NODE OK",checks=(("node score.js","NODE OK"),(consume(-5,7),"NODE OK"),(consume(0,0),"NODE OK")))

        yield page("html-landmarks",f"Create standalone index.html with title {tag!r}, a header, main and footer landmark, and h1 text {ident!r}. No external assets.",f"tag('title',{tag!r}) and tag('h1',{ident!r}) and tag('header') and tag('main') and tag('footer')")
        yield page("html-navigation",f"Create index.html with a nav linking to #agenda-{i}, a section id agenda-{i}, and a heading 'Agenda {i}'. Use link text Agenda.",f"tag('nav') and tag('a','Agenda',href='#agenda-{i}') and tag('section',id='agenda-{i}') and tag('h2','Agenda {i}')")
        yield page("html-table",f"Create index.html with a table caption {tag!r}, header cells Item and Count, and one row with item {ident!r} and count {b}.",f"tag('table') and tag('caption',{tag!r}) and tag('th','Item') and tag('th','Count') and tag('td',{ident!r}) and tag('td','{b}') and total('td')==2")
        yield page("html-accessible-form",f"Create index.html containing a form with label Email for input id mail-{i}; set type=email and required. Include a submit button labeled Join. The form is a local demo only.",f"tag('form') and tag('label','Email',**{{'for':'mail-{i}'}}) and tag('input',id='mail-{i}',type='email') and any(k=='input' and a.get('id')=='mail-{i}' and 'required' in a for k,a,_ in nodes) and tag('button','Join',type='submit')")
        yield page("html-time-article",f"Create an index.html article with an h1 titled {tag!r} and a time element displaying December {i} with datetime 2026-12-{i:02d}.",f"tag('article') and tag('h1',{tag!r}) and tag('time','December {i}',datetime='2026-12-{i:02d}')")
        yield page("html-disclosure",f"Create index.html with a closed details widget. Its summary must say {tag!r}, and body paragraph must say 'Details for {ident}'.",f"tag('summary',{tag!r}) and tag('p','Details for {ident}') and any(k=='details' and 'open' not in a for k,a,_ in nodes)")
        yield page("html-inline-svg",f"Create index.html with an inline SVG using viewBox 0 0 100 100 and role img, aria-label {tag!r}, and a circle with cx={20+i}, cy=50, r=10.",f"tag('svg',viewbox='0 0 100 100',role='img',**{{'aria-label':{tag!r}}}) and tag('circle',cx='{20+i}',cy='50',r='10')")
        css=f".panel {{ display: grid; gap: {i+4}px; }}"
        csscheck=exact_check("style.css",css+"\n")
        yield page("html-linked-style",f"Create index.html linking style.css using rel stylesheet. Add a main element class panel. Create style.css with exactly this one line plus newline: {css!r}.",f"tag('link',rel='stylesheet',href='style.css') and tag('main',**{{'class':'panel'}})",extra=csscheck)
        yield page("html-status-list",f"Create index.html with title {tag!r}, an unordered list of exactly two list items Alpha {i} and Beta {i}, and a status element using role status with text Ready {i}.",f"tag('title',{tag!r}) and tag('ul') and total('li')==2 and tag('li','Alpha {i}') and tag('li','Beta {i}') and any(a.get('role')=='status' and v.strip()=='Ready {i}' for _,a,v in nodes)")
        app_probe=f"""
const fs=require('node:fs'),vm=require('node:vm');
let value='0', handler=null;
const out={{}};
for (const key of ['textContent','innerText','innerHTML','value']) Object.defineProperty(out,key,{{get:()=>value,set:v=>value=String(v)}});
const button={{addEventListener:(name,fn)=>{{if(name==='click') handler=fn;}}}};
const byId=id=>id==='add-{i}'?button:id==='count-{i}'?out:null;
const onReady=(type,fn)=>{{if(type==='DOMContentLoaded'||type==='load') fn();}};
const document={{getElementById:byId,querySelector:q=>byId(q.replace(/^#/,'')),addEventListener:onReady,readyState:'complete'}};
const window={{document,addEventListener:onReady}};
vm.runInNewContext(fs.readFileSync('app.js','utf8'),{{window,document,console}},{{timeout:600}});
handler=handler||button.onclick;
if(typeof handler!=='function'||value!=='0')process.exit(1);
for(let n=1;n<=5;n++){{handler({{target:button,preventDefault(){{}}}});if(value!==String(n))process.exit(1);}}
console.log('JS OK');
"""
        yield page("html-linked-app",f"Create index.html with output element id count-{i} starting at 0, a button id add-{i} labeled Add one, and app.js linked after those elements. Write ordinary browser JavaScript in app.js that attaches a click handler to the button and increases the displayed count by one per click. No external resources. Use the stated IDs.",f"tag('button','Add one',id='add-{i}') and tag('output','0',id='count-{i}') and tag('script',src='app.js')",extra=((node_command(app_probe),"JS OK"),))


CASES = tuple(cases())
assert len(CASES) == 1000 and len({c.key for c in CASES}) == len(CASES)
assert len({c.family for c in CASES}) == 40
assert len({c.prompt for c in CASES}) == len(CASES)

