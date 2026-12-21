"""Run only on a disposable Windows Actions runner, with the installed candidate."""
from hashlib import sha256
from pathlib import Path
import json
import os
import subprocess
import sys


def geometry(image):
    # The synthetic ODT embeds a solid green 12x10 mm image immediately after the link.
    from PIL import ImageChops
    red, green, blue = image.convert("RGB").split()
    mask = ImageChops.subtract(green, ImageChops.lighter(red, blue)).point(lambda x:255 if x>75 else 0)
    area=mask.crop((300,195,image.width,image.height-30)).getbbox()
    if not area:
        return None
    left, top, right, bottom = area
    return left+300,top+195,right-left,bottom-top


def bookmark(ui, label):
    from PIL import Image
    import time
    ui.click(ui.button(f"ODT QA  {label}").center)
    def snap(name):
        time.sleep(.65)
        left,top,_,_=ui.shot(name+".png")
        with Image.open(ui.out/(name+".png")) as source:
            image=source.convert("RGB")
        if image.size!=(1024,728):
            raise RuntimeError("Windows fixture geometry changed: "+str(image.size))
        return image,left,top
    def zoomed(frame):
        return frame and 77<=frame[2]<=81 and 62<=frame[3]<=68
    for version in ("v1.0.0","v1.0.1"):
        for attempt in range(3):
            item=ui.find(version,lambda n:any(t.startswith(version+"  ·") for t in n.labels))
            ui.click(item.center)
            time.sleep(.5)
            if any(any(t.startswith(version+" · 1") for t in n.labels) for n in ui.api.controls(ui.window)):
                break
        else:
            raise RuntimeError("Selected version not confirmed by page heading")
        for attempt in range(4):
            img,x,y=snap(version+"-zoom"+str(attempt))
            marker=geometry(img)
            if zoomed(marker):
                break
            if not marker:
                continue
            # A short click focused the slider without changing its value in the Windows runner.
            # Keep the mouse down over several egui frames and drag to the clamped maximum.
            if attempt==1:
                ui.click((x+661,y+181))
                ui.keys(["^a", "2", "0", "0", "{ENTER}"])
                continue
            start=(x+568,y+181)
            end=(x+637,y+181)
            ui.guard()
            mouse=ui.api.mouse
            mouse.move(coords=start)
            time.sleep(.2)
            mouse.press(coords=start)
            try:
                for offset in (575,595,615,630,637):
                    ui.guard()
                    mouse.move(coords=(x+offset,y+181))
                    time.sleep(.12)
            finally:
                mouse.release(coords=end)
        else:
            raise RuntimeError("200% zoom not confirmed by embedded image size")
        # 200% page width 1372px. Title ends 101px above link, which is just left of the marker.
        for attempt in range(12):
            img,x,y=snap(version+"-scroll"+str(attempt))
            marker=geometry(img)
            if not marker:
                raise RuntimeError("missing image marker")
            mx,my,w,h=marker
            link_y=my+h-10
            if 212<=link_y<=282:
                break
            ui.guard()
            ui.api.mouse.scroll(coords=(x+560,y+395),wheel_dist=-1 if link_y>282 else 1)
        else:
            raise RuntimeError("title could not be scrolled outside the page viewport")
        link_x=mx-68
        pixels=img.crop((link_x-40,link_y-9,link_x+40,link_y+10))
        if sum(1 for r,g,b in pixels.getdata() if b>r+60 and b>g+50)<25:
            raise RuntimeError("link ink missing")
        ui.guard()
        ui.api.mouse.move(coords=(x+link_x,y+link_y))
        time.sleep(.3)
        ui.click((x+link_x,y+link_y))
        for phase in ("after","settled"):
            current,_,_=snap(version+"-"+phase)
            result=geometry(current)
            if not zoomed(result) or result[1]-my<35:
                raise AssertionError("bookmark did not move the page")
            # The fixture's only title sits 69-27 px above the green image.
            a,b,_,_=result
            title=current.crop((a-220,b-70,a+50,b-28))
            if b-70<190 or sum(1 for v in title.convert("L").getdata() if v<90)<200:
                raise AssertionError("title not visible after jump")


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
    seed="""
import sys,json
sys.path[:0]=sys.argv[1:3]
from desktop import bridge
from odt_cases import seed_saved_revision, AUDIT_ORIGINAL_SHA256
bridge.initialize()
doc=int(sys.argv[3])
base=bridge.detail(doc,"main")["branch"]["head_id"]
record=seed_saved_revision(dict(fixtures=[dict(sha256=AUDIT_ORIGINAL_SHA256)],document_id=doc,branch="main",
    base_version_id=base,initial_blocks=bridge.edit_contents(doc,base)),bridge)
print(json.dumps([base,record["saved_version_id"]]))
"""
    ids=json.loads(subprocess.check_output([str(app/"python/python.exe"),"-E","-s","-B","-c",seed,
        str(app/"app"),str(root/"qa/vm"),str(doc)],env=env))
    _,label,hashes=inspect(doc)
    assert sorted(hashes)==sorted([odt.AUDIT_ORIGINAL_SHA256,odt.AUDIT_SAVED_SHA256])
    api=run.desktop_api("windows",print)
    with run.desktop(api,exe,exe,env,out,print,"bookmark",set()) as ui:
        bookmark(ui,label)
    assert inspect(doc)==[doc,label,hashes]
    return ids


if __name__=="__main__":
    prior=json.loads(Path("prior/results.json").read_text())
    expected={"body-edit","find-replace","cross-style","cross-paragraph","unqualified"}
    assert prior["candidate"]==os.environ["ODT_SOURCE"]
    assert prior["runner"]=="a80ff9cbf6e003bcc437bf04818aad1d2cade7f1"
    assert prior["binary"]=="cd26a40c52dee00e41c24d908b1e403f37fbab04394452c020ded1fdb762a4d9"
    assert prior["cases"]==dict.fromkeys(expected,"passed")|{"bookmark-navigation":"failed"}
    ids=trial("bookmark-navigation")
    Path("odt-evidence/results.json").write_text(json.dumps(dict(candidate=prior["candidate"],
        prior=prior,runner=os.environ["GITHUB_SHA"],versions=ids,
        binary=sha256((Path(os.environ["RUNNER_TEMP"])/"GitDocQA/gitdoc-desktop.exe").read_bytes()).hexdigest(),
        cases=dict.fromkeys(expected|{"bookmark-navigation"},"passed"))))
