"""Long lists are read whole, and a part is never passed off as the whole.

    python tests/test_pages.py

Two real windows of another program: a list view and a data grid, both longer
than they show. The joining of pages is also checked without any window.
"""
import asyncio
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tools_sdk                                               # noqa: E402
from core import pages                                         # noqa: E402

FORM = r"""
param([string]$Log)
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
function Win($title, $x) { $f = New-Object System.Windows.Forms.Form; $f.Text = $title; $f.StartPosition = 'Manual'; $f.Location = New-Object System.Drawing.Point $x, 60; $f.ClientSize = New-Object System.Drawing.Size 480, 360; $f }
$a = Win 'AGI list probe' 40; $b = Win 'AGI grid probe' 560
$lv = New-Object System.Windows.Forms.ListView; $lv.View = 'Details'; $lv.SetBounds(10, 10, 460, 340); $lv.AccessibleName = 'Faturalar'
'Fatura', 'Tutar', 'Durum' | ForEach-Object { $null = $lv.Columns.Add($_, 130) }
0..86 | ForEach-Object { $i = $lv.Items.Add("F-$_"); $null = $i.SubItems.Add("$(100 + $_ % 5)"); $null = $i.SubItems.Add($(if ($_ % 9 -eq 4) { 'Bekliyor' } else { 'Ödendi' })) }
$a.Controls.Add($lv)
$g = New-Object System.Windows.Forms.DataGridView; $g.SetBounds(10, 10, 460, 340); $g.ReadOnly = $true; $g.AllowUserToAddRows = $false; $g.RowHeadersVisible = $false; $g.AccessibleName = 'Siparişler'
'No', 'Ad' | ForEach-Object { $null = $g.Columns.Add($_, $_) }
0..63 | ForEach-Object { $null = $g.Rows.Add("aynı", "satır") }
$b.Controls.Add($g)
$a.Add_Shown({ $b.Show(); [System.IO.File]::WriteAllText($Log, 'ready') }); [System.Windows.Forms.Application]::Run($a)
"""
results = []


def check(name, ok, detail=""):
    results.append((name, bool(ok)))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  {detail}" if detail and not ok else ""), flush=True)


def controls(window, **args):
    return asyncio.run(tools_sdk.find_controls.handler({"window": window, **args}))["content"][0]["text"]


row = lambda *t: [("", x, 0) for x in t]
texts = lambda rows: [t for _, t, _ in rows]
joined = lambda a, b: (lambda drop, more, sure: (drop, "".join(texts(more)), sure))(*pages.join(row(*a), row(*b)))
check("pages that overlap give every row once", joined("abcd", "cdef") == (0, "ef", True))
check("pages that only meet may hide a gap, and that is said", joined("ab", "cd") == (0, "cd", False))
check("the last page again adds nothing", joined("abcd", "bcd") == (0, "", True))
check("rows that all look alike cannot be counted, and that is said", joined("xxx", "xxx")[2] is False)
check("a row cut in half at an edge is taken from the other page", joined("abcde?", "!cdefg") == (1, "fg", True))
check("but not on the word of two rows", joined("abc?", "!bcd") == (0, "!bcd", False))

tmp = Path(tempfile.mkdtemp(prefix="agi-pages-"))
log, script = tmp / "log.txt", tmp / "form.ps1"
script.write_text(FORM, encoding="utf-8-sig")
app = subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-Log", str(log)],
                       creationflags=subprocess.CREATE_NO_WINDOW)
try:
    for _ in range(80):
        if log.exists():
            break
        time.sleep(0.25)
    time.sleep(1)
    for window in ("AGI list probe", "AGI grid probe"):
        check(f"{window}: a partial list says so", "INCOMPLETE LIST" in controls(window), controls(window)[:300])
    view = controls("AGI list probe")
    check("a row is shown with its values", re.search(r"F-3 .*· 103 · Ödendi", view), view[:600])
    t0 = time.time()
    out = controls("AGI list probe", all=True, filter="bekliyor")
    check("every row is read", "87 rows" in out and "NOT SURELY" not in out, out[:300])
    check("and every match is found", re.findall(r"F-(\d+)", out) == [str(n) for n in range(87) if n % 9 == 4], out[:600])
    check("in a few seconds", time.time() - t0 < 6, f"{time.time() - t0:.1f}s")
    out = controls("AGI grid probe", all=True)
    check("rows that look the same are still counted", "64 rows" in out, out[:200])
finally:
    subprocess.run(["taskkill", "/PID", str(app.pid), "/T", "/F"], capture_output=True)

bad = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(bad)}/{len(results)} passed")
sys.exit(1 if bad else 0)
