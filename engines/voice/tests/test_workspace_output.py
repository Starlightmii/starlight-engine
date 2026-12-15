from brain import workspace_output as V


def test_recognizes_explicit_plain_output_contract_only():
    assert V.explicit_contract("Print names comma-separated with no spaces.").separator == ","
    assert V.explicit_contract("Output values pipe separated without whitespace.").separator == "|"
    assert V.explicit_contract("Print the paragraph without spaces.") is None
    assert V.explicit_contract("Print CSV values comma-separated without spaces.") is None
    assert V.explicit_contract("Print items comma-separated without spaces, preserving empty items.") is None
    assert V.explicit_contract("Explain comma-separated names with no spaces.") is None
    assert V.explicit_contract("Print names comma-separated.") is None


def test_exact_list_detects_spaces_duplicate_separators_and_newline():
    contract = V.explicit_contract("Print names comma-separated with no spaces.")
    result = {"returncode": 0, "output": "New York,Paris\n"}
    assert contract.verify(result)["format_check"]["matched"]
    assert contract.verify({"returncode": 0, "output": ""})["format_check"]["matched"]
    for malformed in ("New York, Paris\n", "New York,,Paris\n", "New York\n,Paris\n"):
        observed = contract.verify({"returncode": 0, "output": malformed})
        assert observed["format_check"]["matched"] is False
        assert "error" in observed and observed["returncode"] == 0
        assert observed["output"] == malformed
    assert "format_check" not in contract.verify({"returncode": 1, "output": "error"})


def test_only_direct_sandbox_artifact_invocations_are_identified():
    assert V.script_run_artifact("python3 ./run.py --utc") == "run.py"
    assert V.script_run_artifact("cd /workspace && python3 run.py") == "run.py"
    assert V.script_run_artifact(" cd /workspace && python3 sub/run.py\n") == "sub/run.py"
    assert V.script_run_artifact("cd /tmp && python3 run.py") is None
    assert V.script_run_artifact("cd /workspace && python3 run.py; echo second") is None
    assert V.script_run_artifact("cd /workspace && python3 run.py | sort") is None
    assert V.script_run_artifact("bash '/workspace/sub dir/run.sh'") == "sub dir/run.sh"
    assert V.script_run_artifact("./out/run") == "out/run"
    assert V.script_run_artifact("python3 /home/user/run.py") is None
    assert V.script_run_artifact("python3 ../run.py") is None
    assert V.script_run_artifact("python3 -c 'print(1)'") is None
    assert V.script_run_artifact("python3 run.py | sort") is None
    assert V.script_run_artifact("cat run.py") is None


def test_explicit_artifact_readback_enforces_native_tag_and_toml_root():
    html = V.explicit_artifact_contract("Create ui.html with output element id reading and a time element.")
    assert html.filename == "ui.html"
    assert "<output>" in html.issue({"content": "<div></div><time></time>"})
    assert 'id="reading"' in html.issue({"content": "<output></output><time></time>"})
    assert html.issue({"content": '<output id="reading"></output><time></time>'}) is None
    assert html.issue({"content": "<!-- <output> --><time></time>"})
    toml = V.explicit_artifact_contract("Write config.toml with a root setting ready=true and a [job] table.")
    assert toml.issue({"content": "[root]\nready=true"})
    assert toml.issue({"content": "ready=1"})
    assert toml.issue({"content": 'ready=true\n[job]\nname="worker"'}) is None
    assert toml.issue({"content":"ready=true", "truncated":True})
    assert V.explicit_artifact_contract("Describe an HTML file with output element.") is None
    assert V.explicit_artifact_contract("Write a.html and b.html with output element.") is None

def test_file_contract_respects_workspace_path_identity():
    match = V.explicit_artifact_contract("Create /workspace/ui/view.html with an output element.")
    assert match.filename == "ui/view.html"
    assert V.explicit_artifact_contract("Create /tmp/view.html with an output element.") is None
    assert V.explicit_artifact_contract("Create ../view.html with an output element.") is None
    assert V.explicit_artifact_contract("Create view.html.bak with an output element.") is None


def test_html_explicit_document_kind_and_attributes_are_bound_to_the_right_elements():
    prompt="Create news.html article with a time element displaying July 5 with datetime 2027-07-05."
    c=V.explicit_artifact_contract(prompt)
    assert c.html_tags == ("article","time")
    assert "<article>" in c.issue({"content":'<time datetime="2027-07-05">July 5</time>'})
    assert "datetime" in c.issue({"content":'<article datetime="2027-07-05"><time>July 5</time></article>'})
    assert c.issue({"content":'<article><time datetime="2027-07-05">July 5</time></article>'}) is None
    assert "requested text" in c.issue({"content":'<article><time datetime="2027-07-05">July 5, 2027</time></article>'})
    assert c.issue({"content":'<template><article><time datetime="2027-07-05">July 5</time></article></template>'})

    app=V.explicit_artifact_contract("Create index.html with output element id count-7, and a button id add-7.")
    assert app.issue({"content":'<output id="add-7"></output><button id="count-7"></button>'})
    assert app.issue({"content":'<output id="count-7"></output><button id="add-7"></button>'}) is None


def test_single_json_target_uses_parseable_standard_json():
    contract=V.explicit_artifact_contract("Create report.json with the forecast.")
    assert contract is not None and contract.filename=="report.json"
    assert contract.issue({"content":'{"ready":true}'}) is None
    assert contract.issue({"content":'{"ready":NaN}'})=="the written file is not valid JSON"
    assert contract.issue({"content":'{"ready":}'})=="the written file is not valid JSON"


def test_inline_json_request_does_not_trigger_a_file_write_check():
    assert V.explicit_artifact_contract("Write report.json as an example. Do not save a file.") is None
    assert V.explicit_artifact_contract("Create report.json in this format. Reply with JSON only.") is None


def test_input_json_does_not_become_a_required_output_artifact():
    assert V.explicit_artifact_contract("Build an app that reads config.json.") is None
    assert V.explicit_artifact_contract("Create a chart from config.json.") is None
    assert V.explicit_artifact_contract("Create a JSON file named report.json with the totals.").filename=="report.json"
    assert V.explicit_artifact_contract("Write the results to report.json.").filename=="report.json"


def test_explicit_plain_landmarks_and_table_labels():
    c=V.explicit_artifact_contract("Create page.html with title 'Orbit', a header, main and footer landmark, and h1 text 'Hello'.")
    assert set(c.html_tags)=={"title","header","main","footer","h1"}
    assert c.issue({"content":"<title>Orbit</title><header></header><main><h1>Hello</h1></main><footer></footer>"}) is None
    assert c.issue({"content":"<title>Orbit</title><header></header><main><h1>Wrong</h1></main><footer></footer>"})
    c=V.explicit_artifact_contract("Create table.html with a table caption 'Stock', header cells Name and Quantity, and one row with item 'a' and count 1.")
    assert ("caption","Stock") in c.html_text and ("th","Name") in c.html_text and ("th","Quantity") in c.html_text
    assert set(c.html_tags)=={"table","caption","th","td","tr"}
    assert c.issue({"content":"<table><caption>Stock</caption><tr><th>Name</th><th>Quantity</th></tr><tr><td>a</td><td>1</td></tr></table>"}) is None
    assert c.issue({"content":"<table><caption>Stock</caption><tr><td>Name</td><td>Quantity</td></tr></table>"})


def test_explicit_json_fields_are_checked_with_exact_types_and_keys():
    c=V.explicit_artifact_contract("Create preferences.json with only these keys: label (string 'moon'), visible (boolean false), count (integer 2). Valid JSON.")
    assert c.issue({"content":'{"label":"moon","visible":false,"count":2}'}) is None
    for bad in ('{"label":"moon","visible":0,"count":2}', '{"label":"moon","visible":false,"count":2.0}', '{"label":"moon","visible":false,"count":2,"extra":0}', '{"label":"wrong","visible":false,"count":2}', '{"label":"moon","label":"moon","visible":false,"count":2}'):
        assert c.issue({"content":bad})
    ambiguous=V.explicit_artifact_contract("Create preferences.json with only these keys: label, visible, count.")
    assert not ambiguous.json_fields


def test_virtual_file_path_alias_does_not_allow_host_or_parent_escape(tmp_path,monkeypatch):
    import pytest
    from brain import workspace as W
    monkeypatch.setenv("XDG_DATA_HOME",str(tmp_path))
    result=W.write("/workspace/example.txt","verified")
    assert result["verified"]
    assert W.read("example.txt")["content"]=="verified"
    assert W.read("/workspace/example.txt")["sha256"]==result["sha256"]
    for bad in ("/tmp/example.txt","/workspace/../escape.txt","/workspace-other/example.txt","../escape.txt"):
        with pytest.raises(ValueError):
            W.path(bad,missing=True)
    (W.root()/"link").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        W.path("/workspace/link/out.txt",missing=True)
