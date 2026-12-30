"""Setting controls directly, on a real window of a real other program.

    python tests/test_setter.py

A small Windows Forms window is opened, driven through do_steps, and writes
down what really reached it. Nothing else on the desktop is touched.
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tools_sdk                                               # noqa: E402
from core import locator                                       # noqa: E402

FORM = r"""
param([string]$Log)
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
[System.Threading.Thread]::CurrentThread.CurrentCulture = 'tr-TR'
function Note($t) { [System.IO.File]::AppendAllText($Log, "$t`n", (New-Object System.Text.UTF8Encoding $false)) }
$f = New-Object System.Windows.Forms.Form; $f.Text = 'AGI set probe'; $f.StartPosition = 'Manual'
$f.Location = New-Object System.Drawing.Point 80, 60; $f.ClientSize = New-Object System.Drawing.Size 620, 560
function Add($type, $y, $h, $name) { $c = New-Object "System.Windows.Forms.$type"; $c.SetBounds(160, $y, 420, $h); $c.AccessibleName = $name; $f.Controls.Add($c); $c }
$l = New-Object System.Windows.Forms.Label; $l.Text = 'Müşteri'; $l.SetBounds(10, 12, 140, 24); $f.Controls.Add($l)
$text = Add TextBox 10 24 'Müşteri'
$combo = Add ComboBox 45 24 'Şehir'; $combo.DropDownStyle = 'DropDownList'; $null = $combo.Items.AddRange(@('Ankara', 'İzmir', 'Iğdır')); $combo.Add_SelectedIndexChanged({ Note "chosen $($combo.Text)" })
$check = Add CheckBox 80 24 'Hızlı'; $check.Text = 'Hızlı'
$l2 = New-Object System.Windows.Forms.Label; $l2.Text = 'Tarih'; $l2.SetBounds(10, 117, 140, 24); $f.Controls.Add($l2); $l2.BringToFront()
$date = Add DateTimePicker 115 24 'Tarih'; $date.Format = 'Short'
$num = Add NumericUpDown 150 24 'Adet'
$track = Add TrackBar 185 40 'Ses'; $track.Maximum = 100
$list = Add ListBox 235 120 'Kayıtlar'; 1..300 | ForEach-Object { $null = $list.Items.Add("Kayıt $_") }
$memo = Add TextBox 520 90 'Metin'; $memo.Multiline = $true; $memo.Height = 60; $memo.Text = "Plan`r`nSalı: saat 14:00, salon 2 ve bir hayli uzun bir açıklama daha`r`nÇarşamba: saat 14:00, salon 5"
$rich = Add RichTextBox 590 60 'Zengin'; $rich.Text = "bir iki üç`ndört beş altı"; $rich.Select(0, 3); $rich.SelectionFont = New-Object System.Drawing.Font 'Segoe UI', 12, ([System.Drawing.FontStyle]::Bold); $rich.Select(0, 0)
$ro = Add TextBox 370 24 'Kilitli'; $ro.Text = 'sabit'; $ro.ReadOnly = $true
$rich.Add_LostFocus({ $rich.Select(0, 3); $x = $rich.SelectionFont.Bold; $rich.Select(4, 3); Note "rich $x $($rich.SelectionFont.Bold) $($rich.Lines -join '/')" })
$b = Add Button 410 40 'Sil'; $b.Text = 'Sil'
$b.Add_Click({ $a = [System.Windows.Forms.MessageBox]::Show('Emin misiniz?', 'AGI set onay', 'YesNo'); Note "answer $a" })
$s = Add Button 460 40 'Kaydet'; $s.Text = 'Kaydet'
$s.Add_Click({ Note ("saved {0}|{1}|{2}|{3:dd.MM.yyyy}|{4}|{5}|{6}" -f $text.Text, $combo.Text, $check.Checked, $date.Value, $num.Value, $track.Value, $list.SelectedItem) })
$f.Add_Shown({ Note 'ready' }); [System.Windows.Forms.Application]::Run($f)
"""
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail and not ok else ""), flush=True)


def call(tool, **args):
    return asyncio.run(getattr(tools_sdk, tool).handler(args))["content"][0]["text"]


def steps(*items, window="AGI set probe"):
    t0 = time.time()
    out = call("do_steps", window=window, steps=json.dumps(list(items)))
    return out, time.time() - t0


from core.setter import date_parts                              # noqa: E402
check("dates are read as people write them",
      [date_parts(*a) for a in (("17.02.2027", "mdy"), ("2027-02-17", "dmy"), ("17/02/2027", "mdy"),
                                ("02/03/2027", "mdy"), ("02/03/2027", "dmy"))]
      == [[2, 17, 2027], [17, 2, 2027], [2, 17, 2027], [2, 3, 2027], [2, 3, 2027]])
tmp = Path(tempfile.mkdtemp(prefix="agi-set-"))
log, script = tmp / "log.txt", tmp / "form.ps1"
script.write_text(FORM, encoding="utf-8-sig")
app = subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-Log", str(log)],
                       creationflags=subprocess.CREATE_NO_WINDOW)
lines = lambda: log.read_text(encoding="utf-8").splitlines() if log.exists() else []
try:
    for _ in range(80):
        if "ready" in lines():
            break
        time.sleep(0.25)
    time.sleep(0.5)
    before = locator.foreground_window()
    out, took = steps({"do": "set", "name": "Müşteri", "value": "Çağla Iğdırlı"}, {"do": "set", "name": "Şehir", "value": "İzmir"},
                      {"do": "set", "name": "Hızlı", "value": "on"}, {"do": "set", "name": "Hızlı", "value": "on"},
                      {"do": "set", "name": "Ses", "value": "70"})
    check("text, dropdown, box and slider in one call", out.startswith("5/5"), out)
    check("and quickly", took < 2.5, f"{took:.1f}s")
    check("the program noticed the dropdown choice", "chosen İzmir" in lines(), lines())
    out, _ = steps({"do": "set", "name": "Tarih", "value": "17.02.2027"}, {"do": "set", "name": "Adet", "value": 12})
    check("a date box and a number box", out.startswith("2/2"), out)
    out, _ = steps({"do": "set", "name": "Şehir", "value": "Paris"})
    check("a choice that is not there fails and changes nothing", "FAIL" in out and "holds 'İzmir'" in out, out)
    out, _ = steps({"do": "set", "name": "Kilitli", "value": "x"})
    view = lambda: asyncio.run(tools_sdk.find_controls.handler({"window": "AGI set probe", "only_named": True, "filter": "", "follow": True}))["content"][0]["text"]
    view()
    memo, _ = steps({"do": "set", "name": "Metin", "find": "saat 14:00", "value": "x"})
    check("a part that is there twice is not guessed", "2 times" in memo and "FAIL" in memo, memo)
    memo, _ = steps({"do": "set", "name": "Metin", "find": "Çarşamba: saat 14:00", "value": "Çarşamba: saat 15:30"})
    check("one part of a long text is changed", "1/1" in memo and "Çarşamba: saat 15:30, salon 5" in memo, memo)
    seen = view()
    check("and a change far into the text is noticed", "Metin" in seen and "\0" not in seen, seen[:400])
    rich, _ = steps({"do": "set", "name": "Zengin", "find": "beş", "value": "BEŞ"})
    steps({"do": "click", "name": "Müşteri", "control": "EditControl"})
    time.sleep(0.3)
    check("a formatted text keeps its formatting", "1/1" in rich and "rich True False bir iki üç/dört BEŞ altı" in lines(), (rich, lines()[-3:]))
    check("a read-only field is refused", "read-only" in out, out)
    out, took = steps({"do": "scroll", "until": "Kayıt 237"}, {"do": "click", "name": "Kayıt 237"})
    check("a long list is scrolled to the entry", out.startswith("2/2"), out)
    out, _ = steps({"do": "scroll", "until": "Kayıt 999"})
    check("and says when it is at neither end", "searched to both ends" in out, out)
    out, _ = steps({"do": "scroll", "name": "Kayıt 300", "until": "Kayıt 12"})
    check("a row's name finds the list around it, and the way back up", out.startswith("1/1"), out)
    out, _ = steps({"do": "click", "name": "Kaydet"})
    time.sleep(0.3)
    check("the program has every value",
          "saved Çağla Iğdırlı|İzmir|True|17.02.2027|12|70|Kayıt 237" in lines(), lines()[-1:])
    out, took = steps({"do": "click", "name": "Sil"})
    view = call("find_controls", window="AGI set probe", follow=True)
    check("a dialog it opened is what comes back", "AGI set onay" in view.splitlines()[0] and "Emin misiniz?" in view, view[:300])
    yes = "Yes" if "Yes" in view else "Evet"
    steps({"do": "click", "name": yes}, window="AGI set onay")
    view = call("find_controls", window="AGI set onay", follow=True)
    check("and the window behind it once it closed", "has closed" in view and "Kaydet" in view, view[:300])
    check("the answer arrived once", [x for x in lines() if x.startswith("answer")] == ["answer Yes"], lines()[-2:])
    view = call("find_controls", window="AGI set probe", filter="kaydet|sil")
    check("a filter takes alternatives", "Kaydet" in view and "Sil" in view and "Ses" not in view, view[:400])
finally:
    subprocess.run(["taskkill", "/PID", str(app.pid), "/T", "/F"], capture_output=True)

bad = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(bad)}/{len(results)} passed")
sys.exit(1 if bad else 0)
