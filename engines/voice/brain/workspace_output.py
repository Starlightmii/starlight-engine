"""Check unambiguous plain output contracts without choosing or running tools."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
import re
import shlex

_DELIMITERS = {"comma": ",", "semicolon": ";", "pipe": "|", "tab": "\t"}
_OUTPUT_CLAUSE = re.compile(r"\b(?:print|emit|output)\b[^.!?\n]{1,320}", re.I)
_DELIMITER = re.compile(r"\b(comma|semicolon|pipe|tab)[ -]+separated\b", re.I)
_TIGHT = re.compile(r"\b(?:no|without) (?:spaces|whitespace)\b", re.I)
_LIST = re.compile(r"\b(?:names?|words?|items?|values?|numbers?|tokens?|list)\b", re.I)
_COMPLEX = re.compile(r"\bcsv\b|\bquot(?:e|ed|ing)\b|\b(?:allow(?:ing)?|preserv(?:e|ing)|includ(?:e|ing)|retain(?:ing)?) (?:the )?(?:blank|empty|missing)\b", re.I)
_INTERPRETERS = re.compile(r"(?:python(?:3(?:\.\d+)?)?|bash|sh|node|ruby|perl)\Z")


@dataclass(frozen=True)
class TightList:
    name: str
    separator: str

    def verify(self, result):
        if (result.get("returncode") != 0 or result.get("error") or result.get("limited")
                or result.get("cancelled") or not isinstance(result.get("output"), str)):
            return result
        observed = result["output"].removesuffix("\n")
        fields = observed.split(self.separator) if observed else []
        issues = []
        if "\n" in observed or "\r" in observed:
            issues.append("output is not one line")
        if any(not field for field in fields):
            issues.append("a separator has an empty item next to it")
        if any(field != field.strip() for field in fields):
            issues.append("items have leading or trailing whitespace")
        checked = {**result, "format_check": {"matched": not issues, "delimiter": self.name}}
        if issues:
            checked["format_check"]["issues"] = issues
            checked["error"] = f"Output does not match the requested {self.name}-separated list: " + "; ".join(issues) + "."
        return checked


def explicit_contract(text):
    """Only recognize an explicit plain-list constraint, not arbitrary intent."""
    if not isinstance(text, str):
        return None
    for clause in _OUTPUT_CLAUSE.findall(text):
        sep = _DELIMITER.search(clause)
        if sep and _TIGHT.search(clause) and _LIST.search(clause) and not _COMPLEX.search(clause):
            name = sep.group(1).casefold()
            return TightList(name, _DELIMITERS[name])
    return None


def artifact_key(name):
    """Identity in the virtual workspace, not a host path resolver."""
    if not isinstance(name, str) or not name or len(name) > 512:
        return None
    path = PurePosixPath(name)
    if path.is_absolute():
        try:
            path = path.relative_to("/workspace")
        except ValueError:
            return None
    if not path.parts or ".." in path.parts:
        return None
    return str(path)


def script_run_artifact(command,cwd="."):
    if not isinstance(command, str):
        return None
    # The terminal already starts here. Recognize the model's redundant
    # cwd prefix for validation only, without permitting arbitrary chaining.
    command, root_cd = re.subn(r"^cd[ \t]+/workspace[ \t]*&&[ \t]*", "", command.strip(), count=1)
    cwd="." if root_cd else cwd
    if any(token in command for token in (";", "|", "&", "<", ">", "$", "`", "\n", "\r", "\\")):
        return None
    try:
        argv = shlex.split(command)
    except ValueError:
        return None
    if not argv:
        return None
    executable = PurePosixPath(argv[0]).name
    if _INTERPRETERS.fullmatch(executable):
        name=argv[1] if len(argv)>1 and not argv[1].startswith("-") else None
    else:
        name=argv[0] if argv[0].startswith(("./","/workspace/")) else None
    if not name or not isinstance(cwd,str):return None
    return artifact_key(str(PurePosixPath(cwd)/name))


@dataclass(frozen=True)
class ArtifactContract:
    """A narrow, literal constraint taken from the current request only."""
    filename: str
    html_tags: tuple[str, ...] = ()
    root_entry: tuple[str, str] | None = None
    html_attrs: tuple[tuple[str, str, str], ...] = ()
    html_text: tuple[tuple[str, str], ...] = ()
    json_fields: tuple[tuple[str, str, object], ...] = ()

    def issue(self, observed):
        body = observed.get("content")
        if observed.get("truncated") or not isinstance(body, str):
            return "the complete written text was not available to check"
        if self.filename.lower().endswith(".json"):
            import json
            def invalid_constant(value):
                raise ValueError("Non-finite JSON constant")
            try:
                def unique_pairs(pairs):
                    decoded={}
                    for key,value in pairs:
                        if key in decoded:raise ValueError("Duplicate JSON key")
                        decoded[key]=value
                    return decoded
                decoded=json.loads(body,parse_constant=invalid_constant,object_pairs_hook=unique_pairs)
            except (ValueError,RecursionError):
                return "the written file is not valid JSON"
            if self.json_fields:
                if not isinstance(decoded,dict) or set(decoded)!={key for key,_,_ in self.json_fields}:
                    return "the JSON must have exactly the explicitly requested top-level keys: "+", ".join(key for key,_,_ in self.json_fields)
                types={"string":str,"boolean":bool,"integer":int}
                for key,kind,value in self.json_fields:
                    if type(decoded[key]) is not types[kind] or decoded[key]!=value:
                        return f"JSON key {key!r} must have the requested {kind} value {value!r}"
        if self.root_entry:
            import tomllib
            key, value = self.root_entry
            try:
                decoded = tomllib.loads(body)
                expected = tomllib.loads(f"{key}={value}")[key]
            except (ValueError, RecursionError):
                return "the written file is not valid TOML"
            found = decoded.get(key)
            if type(found) is not type(expected) or found != expected:
                return f"write {key} = {value} at the top level before any table header (not under a section)"
        if self.html_tags or self.html_attrs or self.html_text:
            from html.parser import HTMLParser
            seen = set()
            attributes = set()
            text_by_tag = set()
            tracked = {tag for tag, _ in self.html_text}

            class Collect(HTMLParser):
                inert = 0

                def __init__(self):
                    super().__init__()
                    self.active = []

                def handle_starttag(self, name, attrs):
                    if name in {"template","script","style"}:
                        self.inert += 1
                    if self.inert:
                        return
                    seen.add(name)
                    attributes.update((name, key, value) for key, value in attrs
                                      if key in {"id","datetime"} and value is not None)
                    if name in tracked:
                        self.active.append((name, []))

                def handle_data(self, data):
                    if not self.inert:
                        for _, parts in self.active:
                            parts.append(data)

                def handle_endtag(self, name):
                    if name in {"template","script","style"}:
                        self.inert = max(0,self.inert-1)
                        return
                    if self.inert:
                        return
                    for index in range(len(self.active)-1,-1,-1):
                        tag,parts=self.active[index]
                        if tag==name:
                            text_by_tag.add((tag," ".join("".join(parts).split())))
                            del self.active[index]
                            break

            try:
                reader=Collect()
                reader.feed(body)
                reader.close()
            except (ValueError, AssertionError):
                return "the HTML could not be parsed"
            missing = set(self.html_tags) - seen
            if missing:
                return "use the requested native HTML element(s): " + ", ".join(f"<{tag}>" for tag in sorted(missing))
            missing_attrs=set(self.html_attrs)-attributes
            if missing_attrs:
                return "set the requested HTML attribute(s): " + ", ".join(
                    f'<{tag}> {key}="{value}"' for tag,key,value in sorted(missing_attrs))
            missing_text=set(self.html_text)-text_by_tag
            if missing_text:
                return "show the requested text in its element: " + ", ".join(
                    f"<{tag}> {value!r}" for tag,value in sorted(missing_text))
        return None


def explicit_artifact_contract(text):
    """Resolve only an explicit creation request with one unambiguous target."""
    if not isinstance(text, str) or len(text) > 4096:
        return None
    if not re.match(r"^\s*(?:please\s+)?(?:create|write|build|generate|make)\b", text, re.I):
        return None
    if re.search(r"\b(?:do not|don.t|never)\s+(?:actually\s+)?(?:create|save|write)\b"
                 r"|\b(?:reply|answer|respond)\s+(?:with\s+)?(?:the\s+)?(?:code|contents|json)\s+only\b"
                 r"|\bwithout\s+saving\b",text,re.I):
        return None
    files = set(re.findall(r"(?<![\w./-])/?(?:[\w.-]+/)*[\w.-]+\.(?:html|toml|json)\b(?![\w/-]|\.[\w./-])", text, re.I))
    if len(files) != 1:
        return None
    filename = artifact_key(next(iter(files)))
    if not filename:
        return None
    if filename.lower().endswith(".json"):
        token=re.escape(next(iter(files)))
        direct=re.match(r"^\s*(?:please\s+)?(?:create|write|build|generate|make)\s+"
                        r"(?:(?:a|an|the|new|standalone|JSON|output|file|named|called)\s+)*"
                        r"[\x60\x22\x27]?"+token+r"\b",text,re.I)
        destination=re.match(r"^\s*(?:please\s+)?write\s+[^.!?\n]{1,110}\b(?:to|into)\s+"
                             r"[\x60\x22\x27]?"+token+r"\b",text,re.I)
        if not (direct or destination):
            return None
        # A deliberately narrow typed-literal syntax: exact key lists with
        # explicit string, boolean or integer values. Unrecognized clauses
        # fall back to syntax verification, not guessed requirements.
        fields=[]
        exact=re.search(r"\b(?:just|only|exactly)\s+these\s+(?:top-level\s+)?keys\s*:\s*([^.\n]{1,600})",text,re.I)
        if exact:
            parts=re.split(r",\s*(?![^()]*\))",exact[1].strip())
            for part in parts:
                m=re.fullmatch(r"\s*(?:and\s+)?([A-Za-z_][\w-]*)\s*\(\s*(string|boolean|integer)\s+(.+?)\s*\)\s*",part,re.I)
                if not m:
                    fields=[]
                    break
                key,kind,literal=m[1],m[2].lower(),m[3]
                if kind=="string" and re.fullmatch(r"(['\x22])([^\r\n]{0,150})\1",literal):
                    value=literal[1:-1]
                elif kind=="boolean" and literal.lower() in ("true","false"):
                    value=literal.lower()=="true"
                elif kind=="integer" and re.fullmatch(r"-?\d{1,12}",literal):
                    value=int(literal)
                else:
                    fields=[]
                    break
                fields.append((key,kind,value))
            if len({x[0] for x in fields})!=len(fields):fields=[]
        return ArtifactContract(filename,json_fields=tuple(fields))
    if filename.lower().endswith(".toml"):
        keys = set(re.findall(r"\b(?:with|include|set|and)\s+(?:a\s+)?(?:root|top-level)\s+(?:setting|key)\s+([A-Za-z_][A-Za-z0-9_-]*)\s*=\s*(true|false|-?\d{1,12})(?!\w|\.\d)", text))
        if len(keys) == 1:
            return ArtifactContract(filename, root_entry=next(iter(keys)))
    else:
        # Only named native elements in an inclusion clause, not general
        # semantic words or arbitrary tags copied into a sample.
        clauses = re.findall(r"\b(?:with|and|include|add|containing|using)\s+(?:an?\s+)?(?:<([a-z][a-z0-9]*)>|(output|time|article|button|details|summary|h[1-6])\s+element\b)", text, re.I)
        tags = {str(m or n).lower() for m, n in clauses}
        # Explicit document kinds adjacent to the target are part of the
        # request, e.g. “create page.html article with ...”.
        form = re.search(re.escape(next(iter(files))) + r"[`\"']?\s+(article|section|nav|aside)\s+(?:with|containing)\b", text, re.I)
        if form:
            tags.add(form[1].lower())
        attrs = set()
        for tag, value in re.findall(r"\b(?:with|and|include|add|containing|using)\s+(?:an?\s+)?(output|button|time|article|section|details|summary|h[1-6])\s+(?:element\s+)?id\s*=?\s*[`'\"]?([A-Za-z][A-Za-z0-9_.:-]{0,63})\b",text,re.I):
            tags.add(tag.lower())
            attrs.add((tag.lower(),"id",value))
        if "time" in tags:
            dates = set(re.findall(r"\bdatetime\s*=?\s*[`'\"]?(\d{4}-\d{2}-\d{2})\b(?!T)",text,re.I))
            if len(dates) == 1:
                attrs.add(("time","datetime",dates.pop()))
        labels = set()
        # Plain-language landmarks explicitly named as a group. Do not
        # treat vague prose such as "main topic" as a native element.
        landmarks=r"(?:header|nav|main|aside|footer|section|article)"
        for group in re.findall(r"\b((?:"+landmarks+r")(?:\s*(?:,\s*(?:and\s+)?|\band\s+)"+landmarks+r")*)\s+landmarks?\b",text,re.I):
            tags.update(x.lower() for x in re.findall(landmarks,group,re.I))
        # Literal titles, captions and headings tied to their native tags.
        for tag,_,value in re.findall(r"\b(title|caption|h[1-6])\s+(?:text\s+|titled\s+|of\s+)?(['\x22])([^'\x22\r\n]{1,100})\2",text,re.I):
            tag=tag.lower()
            tags.add(tag)
            labels.add((tag," ".join(value.split())))
        if re.search(r"\btable\s+caption\b",text,re.I):
            tags.update(("table","caption"))
        for group in re.findall(r"\bheader cells?\s+([A-Za-z][A-Za-z0-9 _-]{0,35}?(?:\s*,\s*[A-Za-z][A-Za-z0-9 _-]{0,35}?)*\s+and\s+[A-Za-z][A-Za-z0-9 _-]{0,35}?)(?=\s*,|\s*[.!?]|\s*$)",text,re.I):
            tags.update(("table","th"))
            for label in re.split(r"\s*,\s*|\s+and\s+",group,flags=re.I):
                if label.strip():labels.add(("th"," ".join(label.split())))
        for heading, _, value in re.findall(r"\b(h[1-6])\s+titled\s+(['\"])([^'\"\r\n]{1,100})\2",text,re.I):
            tags.add(heading.lower())
            labels.add((heading.lower()," ".join(value.split())))
        if re.search(r"\b(?:one|a|an|\d+)\s+(?:data\s+)?rows?\s+with\b",text,re.I) and "table" in tags:
            tags.update(("tr","td"))
        if "time" in tags:
            visible = re.search(r"\btime element displaying\s+([A-Za-z]+\s+\d{1,2}(?:,\s+\d{4})?)\s+with datetime\b",text,re.I)
            if visible:
                labels.add(("time"," ".join(visible[1].split())))
        if tags:
            return ArtifactContract(filename, html_tags=tuple(sorted(tags)), html_attrs=tuple(sorted(attrs)),
                                    html_text=tuple(sorted(labels)))
    return None
