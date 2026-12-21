"""Run only on a disposable Windows Actions runner, with the installed candidate."""
from hashlib import sha256
from pathlib import Path
import json
import os
import subprocess
import sys


def main():
    root = Path.cwd()
    out = root / "odt-evidence"
    out.mkdir(exist_ok=True)
    sys.path[:0] = [str(root / "qa/release/desktop"), str(root / "qa/vm")]
    import run
    import odt_cases as odt
    app = Path(os.environ["RUNNER_TEMP"]) / "GitDocQA"
    exe = app / "gitdoc-desktop.exe"
    db = out / "odt.sqlite"
    env = run.fixture_env(out, db)
    env["GITDOC_ODT_NATIVE_TEXT_QA_SHA256"] = odt.AUDIT_ORIGINAL_SHA256
    sample = out / "quantity.odt"
    subprocess.run([str(app/"python/python.exe"),"-E","-s","-B","-c",
        "import sys;sys.path[:0]=sys.argv[1:3];from odt_cases import fixture_data;open(sys.argv[3],'wb').write(fixture_data())",
        str(app/"app"),str(root/"qa/vm"),str(sample)],env=env,check=True)
    assert run.digest(sample) == odt.AUDIT_ORIGINAL_SHA256
    def inspect(mode):
        code = """
import sys,json,hashlib
sys.path.insert(0,sys.argv[1])
from desktop import bridge
bridge.initialize()
doc = bridge.register(sys.argv[2], 'ODT QA') if sys.argv[3]=='seed' else int(sys.argv[3])
detail=bridge.detail(doc,'main')
print(json.dumps([doc,detail['versions'][0]['version_label'],[hashlib.sha256(bridge.content(doc,v['id'])).hexdigest() for v in detail['versions']]]))
"""
        return json.loads(subprocess.check_output([str(app/"python/python.exe"), "-E", "-s", "-B", "-c",
            code,str(app/"app"),str(sample),str(mode)],env=env))
    doc,label,hashes = inspect("seed")
    assert hashes == [odt.AUDIT_ORIGINAL_SHA256]
    api = run.desktop_api("windows",print)
    used = set()
    for name,value in (("edit",odt.BEFORE), ("reopen",odt.AFTER)):
        with run.desktop(api,exe,exe,env,out,print,name,used) as ui:
            try:
                ui.click(ui.button(f"ODT QA  {label}").center)
                ui.click(ui.button("본문 편집").center)
                row=ui.find("quantity paragraph",lambda n:any(value in s and "·" in s for s in n.labels))
                ui.click(row.center)
                def focus_body():
                    for attempt in range(2):
                        ui.click(ui.text(value).center)
                        try:
                            run.wait_for("focused ODT body",lambda: ui.unique(api.controls(ui.window),
                                lambda n:n.role in ui.EDIT and n.value==value and n.keyboard_focused),timeout=4)
                            return
                        except run.WaitTimeout:
                            if attempt:
                                raise
                focus_body()
                ui.shot(name+".png")
                if name=="edit":
                    for attempt in range(2):
                        ui.keys(["{HOME}", "right","right","right","right","right"])
                        ui.keys(["left"],shift=True)
                        ui.keys("8")
                        try:
                            run.wait_for("edited ODT body",lambda: ui.unique(api.controls(ui.window),
                                lambda n:n.role in ui.EDIT and n.value==odt.AFTER),timeout=5)
                            break
                        except run.WaitTimeout:
                            if attempt or not any(n.value==odt.BEFORE and n.role in ui.EDIT
                                                  for n in api.controls(ui.window)):
                                raise
                            focus_body()
                    ui.text(odt.AFTER)
                    ui.shot("changed.png")
                    ui.click(ui.button("수정안 저장").center)
                    outcome = ui.find("save dialog or newly registered version", lambda node:
                        ui.usable(node,ui.FIELD,"변경 사유 (선택)") or ui.usable(node,ui.BUTTON,"ODT QA  v1.0.1"))
                    if ui.labeled(outcome,"변경 사유 (선택)"):
                        ui.submit_save_modal()
                    ui.button("ODT QA  v1.0.1")
                    ui.button("본문 편집")
                    current,version,stored = inspect(doc)
                    if current!=doc or version!="v1.0.1" or label==version or sorted(stored)!=sorted(
                            [odt.AUDIT_ORIGINAL_SHA256,odt.AUDIT_SAVED_SHA256]):
                        raise ValueError("Save did not preserve the original and add the expected ODT")
                    ui.shot("saved.png")
            except Exception:
                ui.shot("failed.png")
                raise
        _,label,hashes=inspect(doc)
        assert sorted(hashes)==sorted([odt.AUDIT_ORIGINAL_SHA256,odt.AUDIT_SAVED_SHA256]),hashes
    receipt=dict(candidate=os.environ["ODT_SOURCE"],runner=os.environ["GITHUB_SHA"],
        case="editor.odt.native-text-save.windows-gui",binary=run.digest(exe),versions=hashes)
    (out/"passed.json").write_text(json.dumps(receipt))


if __name__ == "__main__":
    main()
