"""Run only on a disposable Windows Actions runner, with the installed candidate."""
from hashlib import sha256
from pathlib import Path
import json
import os
import subprocess
import sys


def bookmark(ui, label):
    import time
    ui.click(ui.button(f"ODT QA  {label}").center)
    slider = ui.find("zoom", lambda n: "확대" in n.labels and n.enabled)
    ui.click(slider.center)
    ui.keys(["{END}"])
    ui.find("200% zoom", lambda n: "200%" in n.labels or
            ("확대" in n.labels and str(n.value).rstrip("%") in ("200", "200.0")))
    for version in ("v1.0.0", "v1.0.1"):
        ui.click(ui.find(version, lambda n: any(t.startswith(version + "  ·") for t in n.labels)).center)
        time.sleep(1)
        def visible(text):
            return ui.unique(ui.api.controls(ui.window), lambda n: text in n.labels and
                             n.bounds[3] > n.bounds[1] >= slider.bounds[3])
        ui.shot(version+"-initial.png")
        title = visible("합성 문서 제목")
        if not title:
            raise RuntimeError("title not accessible in Windows viewer")
        for _ in range(12):
            link = visible("제목으로 이동")
            if link and not visible("합성 문서 제목"):
                break
            ui.guard()
            ui.api.mouse.scroll(coords=tuple(map(round,title.center)), wheel_dist=-1)
            time.sleep(0.25)
        else:
            raise RuntimeError("cannot isolate the bookmark link")
        ui.shot(version+"-before.png")
        ui.click(link.center)
        time.sleep(1)
        ui.shot(version+"-after.png")
        if not visible("합성 문서 제목"):
            raise AssertionError("bookmark did not restore the title")


def select_confirmed(ui, run, label, target, confirmed):
    # A pending preview can reflow the modal. Never reuse coordinates or replay input/save.
    import time
    for attempt in range(3):
        ui.guard()
        controls = ui.api.controls(ui.window)
        if ui.unique(controls, confirmed):
            return
        node = ui.find(label, target)
        time.sleep(.25)
        fresh = ui.find(label, target)
        if node.bounds != fresh.bounds:
            continue
        ui.click(fresh.center)
        try:
            run.wait_for(label, lambda: ui.unique(ui.api.controls(ui.window), confirmed), timeout=3)
            return
        except run.WaitTimeout:
            ui.shot(f"selection-{attempt}.png")
    raise RuntimeError("Unconfirmed selection: " + label)


def trial(scenario):
    root = Path.cwd()
    out = root / "odt-evidence" / scenario
    out.mkdir(exist_ok=True, parents=True)
    sys.path[:0] = [str(root / "qa/release/desktop"), str(root / "qa/vm")]
    import run
    import odt_cases as odt
    app = Path(os.environ["RUNNER_TEMP"]) / "GitDocQA"
    exe = app / "gitdoc-desktop.exe"
    db = out / "odt.sqlite"
    env = run.fixture_env(out, db)
    env["GITDOC_ODT_NATIVE_TEXT_QA_SHA256"] = odt.AUDIT_ORIGINAL_SHA256
    if scenario == "unqualified":
        env.pop("GITDOC_ODT_NATIVE_TEXT_QA_SHA256", None)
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
                ui.find("quantity paragraph", lambda n:any(value in s and "·" in s for s in n.labels))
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
                if name == "edit" and scenario != "body-edit":
                    select_confirmed(ui,run,"find mode",lambda n:"찾기·바꾸기" in n.labels and n.enabled,
                                     lambda n:ui.usable(n,ui.FIELD,"찾을 문구"))
                    for field,key in (("찾을 문구","find"),("바꿀 문구","replacement")):
                        select_confirmed(ui,run,field,lambda n:ui.usable(n,ui.FIELD,field),
                                         lambda n:ui.usable(n,ui.FIELD,field) and n.keyboard_focused)
                        ui.guard()
                        text=odt.SCENARIOS[scenario][key]
                        api.keyboard.send_keys(text, vk_packet=True)
                        ui.text(text)
                else:
                    select_confirmed(ui,run,"select quantity",lambda n:any(value in s and "·" in s for s in n.labels),
                                     lambda n:n.role in ui.EDIT and n.value==value)
                    focus_body()
                ui.shot(name+".png")
                if name=="edit":
                    for attempt in range(2 if scenario == "body-edit" else 0):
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
                    if scenario == "body-edit":
                        ui.text(odt.AFTER)
                    ui.shot("changed.png")
                    save=ui.button("수정안 저장").center
                    if scenario=="body-edit":
                        ui.guard()
                        coords=tuple(map(round,save))
                        api.mouse.press(coords=coords)
                        try:
                            ui.keys("8")
                        finally:
                            api.mouse.release(coords=coords)
                    else:
                        ui.click(save)
                    if scenario in ("cross-style","cross-paragraph","unqualified"):
                        expected="검증된 ODT" if scenario=="unqualified" else "서식 구간"
                        ui.find("rejection",lambda n:any(expected in t for t in n.labels))
                        ui.shot("rejected.png")
                        assert inspect(doc)==[doc,label,[odt.AUDIT_ORIGINAL_SHA256]]
                        return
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
    if scenario=="body-edit":
        (out/"edit-complete.json").write_text(json.dumps(hashes))
        with run.desktop(api,exe,exe,env,out,print,"bookmark",used) as ui:
            bookmark(ui,label)
        assert inspect(doc)==[doc,label,hashes]
    return hashes


if __name__ == "__main__":
    import traceback
    out=Path("odt-evidence")
    out.mkdir(exist_ok=True)
    results={}
    for case in ("find-replace","cross-style","cross-paragraph","unqualified","body-edit"):
        try:
            trial(case)
            results[case]="passed"
            if case=="body-edit":
                results["bookmark-navigation"]="passed"
        except Exception:
            traceback.print_exc()
            if case=="body-edit" and (out/case/"edit-complete.json").exists():
                results[case]="passed"
                results["bookmark-navigation"]="failed"
            else:
                results[case]="failed"
        print(case,results,flush=True)
        (out/"results.json").write_text(json.dumps(dict(candidate=os.environ["ODT_SOURCE"],
            runner=os.environ["GITHUB_SHA"],binary=sha256((Path(os.environ["RUNNER_TEMP"])/
            "GitDocQA/gitdoc-desktop.exe").read_bytes()).hexdigest(),cases=results)))
    if len(results)!=6 or set(results.values())!={"passed"}:
        raise SystemExit(1)
