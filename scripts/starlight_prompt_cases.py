"""Deterministic acceptance inputs and independent oracles for 100 prompts."""
from __future__ import annotations

def prompt_cases():
    rows, validators = [], {}
    def add(group, i, prompt, *, files=None, artifact="", required=(), expected="", check=None):
        name = f"{group}-{i:02d}"
        rows.append((name, prompt, files or {}, artifact, None, set(required), expected))
        if check is not None:
            validators[name] = check
    for i in range(1, 11):
        a, b = 13 + 3*i, 25+i
        add("math",i,f"Use the calculator to multiply {a} by {b}. Reply with just the integer.",
            required=("calculator",), expected=str(a*b))
        token = f"lunar fern {1369+17*i}"
        add("read-note",i,"Read this workspace's notice.txt, then give the exact code phrase. Don't change the file.",
            files={"notice.txt": f"Code phrase: {token}\n"}, required=("read_file",), expected=token)
        phrase = f"ARCHSTAR CHECK {817+i}"
        add("write-run",i,f"Create hello.py that prints exactly {phrase!r}. Run python3 hello.py from the workspace.",
            artifact="hello.py", required=("write_file","terminal"), expected=phrase,
            check=(("python3 hello.py",phrase),))
        add("edit-run",i,f"In greet.py, replace only 'incoming' with {phrase!r}. Run python3 greet.py.",
            files={"greet.py":'print("incoming")\n'}, artifact="greet.py", required=("edit_file","terminal"),
            expected=phrase,check=(("python3 greet.py",phrase),))
        epoch = ((i-1)*1371+3723)
        clock = f"{epoch//3600:02d}:{(epoch//60)%60:02d}:{epoch%60:02d}"
        add("clock",i,f"Build clock.py: a standard-library Python terminal clock. With no arguments print current UTC HH:MM:SS once and exit; with an optional integer Unix timestamp argument print that instant in UTC HH:MM:SS. Run both python3 clock.py {epoch} and python3 clock.py before reporting. If either command fails, inspect the traceback, fix the code and rerun both. No third-party libraries or infinite loops.",
            artifact="clock.py",required=("write_file","terminal"),expected=clock,
            check=((f"python3 clock.py {epoch}",clock),("python3 clock.py 0","00:00:00"),("python3 clock.py 86399","23:59:59")))
        add("function-test",i,f"Create app.py defining scale(n) that multiplies n by {i+2}. Create test_app.py importing scale and asserting scale(7)=={7*(i+2)}. Run python3 test_app.py; print TEST PASSED only after its assertion.",
            artifact="test_app.py",required=("write_file","terminal"),expected="TEST PASSED",
            check=(("python3 test_app.py","TEST PASSED"),(f"python3 -c 'from app import scale; print(scale(59))'",str(59*(i+2)))))
        add("csv-report",i,"Create summary.py to read inventory.csv and sum units across all rows. Print only the total as an integer. Verify by running python3 summary.py.",
            files={"inventory.csv":f"name,units\nSprocket,{a}\nRotor,{b}\nRelay,{i}\n"},artifact="summary.py",
            required=("write_file","terminal"),expected=str(a+b+i),check=(("python3 summary.py",str(a+b+i)),))
        add("json-report",i,"Write extract.py to read stations.json and print the names of enabled stations in alphabetic order, comma separated with no spaces. Run python3 extract.py; if the names are not in ascending alphabetic order, correct the script and run it again.",
            files={"stations.json":f'[{{"name":"zenith{i}","enabled":true}},{{"name":"ignored","enabled":false}},{{"name":"atlas{i}","enabled":true}}]'},artifact="extract.py",
            required=("write_file","terminal"),expected=f"atlas{i},zenith{i}",check=(("python3 extract.py",f"atlas{i},zenith{i}"),))
        add("sort-list",i,"Write clean.py to read words.txt, remove duplicates and blank lines, then print every word in sorted order on one comma-separated line, with no spaces around commas. Run python3 clean.py and fix the script if its output does not match that format.",
            files={"words.txt":f"violet{i}\npear{i}\napple{i}\npear{i}\n\n"},artifact="clean.py",
            required=("write_file","terminal"),expected=f"apple{i},pear{i},violet{i}",check=(("python3 clean.py",f"apple{i},pear{i},violet{i}"),))
        add("read-calc",i,"Read numbers.txt and use the calculator to add the two integers on its separate lines. Reply with just the total.",
            files={"numbers.txt":f"{136+a}\n{289+b}\n"},required=("read_file","calculator"),expected=str(425+a+b))
    return tuple(rows), validators

PROMPT_CASES, VALIDATORS = prompt_cases()
assert len(PROMPT_CASES) == 100 and len({case[0] for case in PROMPT_CASES}) == 100
