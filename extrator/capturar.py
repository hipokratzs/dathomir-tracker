"""Captura prints da janela do SWGoH com uma tecla de atalho.

REGRA: este programa so LE a tela. Ele nunca envia clique, tecla, foco ou qualquer
outro input para a janela do jogo. Voce navega e rola a lista; o programa so fotografa.

Uso (na pasta do tracker):
  .venv\\Scripts\\python extrator\\capturar.py --fase 3
  .venv\\Scripts\\python extrator\\capturar.py --fase 3 --data 2026-12-12

Teclas (atalhos globais registrados no Windows, sem gancho de teclado):
  F9   salva um print so da janela do jogo
  F8   troca a etiqueta da metrica usada no nome do arquivo (auto, gp, tp, cm, sm)
  F10  encerra

Os arquivos vao para capturas/AAAA-MM-DD_faseN/. Prints do celular podem ser colocados
na mesma pasta; o extrator le todos os .png/.jpg dela.
"""
import argparse
import ctypes
import ctypes.wintypes as wt
import datetime
import os
import sys

import mss
import mss.tools

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TITLE_HINTS = ("galaxy of heroes",)  # parte do titulo da janela, sem diferenciar maiusculas
METRICS = ["auto", "gp", "tp", "cm", "sm"]
METRIC_NAMES = {"auto": "detectar pelo texto da tela", "gp": "GP deployed", "tp": "territory points",
                "cm": "combat missions", "sm": "special missions"}

user32 = ctypes.windll.user32
try:  # coordenadas reais em telas com escala (125%, 150%)
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    user32.SetProcessDPIAware()

WM_HOTKEY = 0x0312
VK = {"F8": 0x77, "F9": 0x78, "F10": 0x79}
MOD_NOREPEAT = 0x4000


def find_game_window():
    """Procura a janela pelo titulo. So leitura (EnumWindows / GetWindowText)."""
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if any(h in buf.value.lower() for h in TITLE_HINTS):
                found.append((hwnd, buf.value))
        return True

    user32.EnumWindows(cb, 0)
    return found[0] if found else (None, None)


def client_rect(hwnd):
    """Area util da janela (sem bordas e barra de titulo), em coordenadas de tela."""
    r = wt.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(r))
    pt = wt.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    return {"left": pt.x, "top": pt.y, "width": r.right - r.left, "height": r.bottom - r.top}


def snap(outdir, metric, counter):
    hwnd, title = find_game_window()
    if not hwnd:
        print("  Janela do jogo nao encontrada (procuro por 'Galaxy of Heroes' no titulo).")
        return counter
    if user32.IsIconic(hwnd):
        print("  A janela do jogo esta minimizada; restaure-a e aperte F9 de novo.")
        return counter
    box = client_rect(hwnd)
    if box["width"] < 100 or box["height"] < 100:
        print(f"  Janela pequena demais: {box}")
        return counter
    work = wt.RECT()  # area do monitor sem a barra de tarefas
    user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0)
    fullscreen = box["left"] == 0 and box["top"] == 0 and box["width"] == user32.GetSystemMetrics(0) \
        and box["height"] == user32.GetSystemMetrics(1)
    if not fullscreen and box["top"] + box["height"] > work.bottom or box["left"] + box["width"] > work.right:
        print("  Aviso: parte da janela fica atras da barra de tarefas e sai cortada no print. "
              "Diminua a janela do jogo ou use a barra de tarefas com ocultar automaticamente.")
    counter += 1
    stamp = datetime.datetime.now().strftime("%H%M%S")
    tag = "" if metric == "auto" else metric + "_"
    name = f"{tag}{counter:03d}_{stamp}.png"
    with mss.mss() as sct:
        img = sct.grab(box)
        mss.tools.to_png(img.rgb, img.size, output=os.path.join(outdir, name))
    print(f"  [{counter:03d}] {name}  ({box['width']}x{box['height']}, metrica: {METRIC_NAMES[metric]})")
    return counter


def continuous(outdir, counter, seconds):
    """Modo continuo: fotografa sozinho cada tela nova que fica parada (lista rolada e assentada).
    Continua so lendo a tela; quem rola a lista e voce (ou quem estiver no controle do PC)."""
    import time
    import numpy as np
    hwnd, _ = find_game_window()
    if not hwnd:
        sys.exit("Janela do jogo nao encontrada.")
    box = client_rect(hwnd)
    small = lambda im: np.asarray(im)[::8, ::8, :3].astype(np.int16)
    prev = last_saved = None
    t_end = time.time() + seconds
    with mss.mss() as sct:
        while time.time() < t_end:
            img = sct.grab(box)
            cur = small(img)
            stable = prev is not None and np.abs(cur - prev).mean() < 1.0
            new = last_saved is None or np.abs(cur - last_saved).mean() > 4.0
            if stable and new:
                counter += 1
                name = f"{counter:03d}_{datetime.datetime.now().strftime('%H%M%S')}.png"
                mss.tools.to_png(img.rgb, img.size, output=os.path.join(outdir, name))
                print(f"  [{counter:03d}] {name}", flush=True)
                last_saved = cur
            prev = cur
            time.sleep(0.4)
    print(f"Fim. {counter} print(s) em {outdir}")


def main():
    ap = argparse.ArgumentParser(description="Captura prints da janela do SWGoH (so leitura).")
    ap.add_argument("--fase", type=int, required=True, help="numero da fase da TB (1 a 6)")
    ap.add_argument("--data", default=datetime.date.today().isoformat(), help="AAAA-MM-DD (padrao: hoje)")
    ap.add_argument("--continuo", type=int, metavar="SEGUNDOS",
                    help="sem tecla: salva sozinho cada tela nova parada, durante SEGUNDOS")
    a = ap.parse_args()
    datetime.date.fromisoformat(a.data)
    outdir = os.path.join(ROOT, "capturas", f"{a.data}_fase{a.fase}")
    os.makedirs(outdir, exist_ok=True)
    counter = len([f for f in os.listdir(outdir) if f.lower().endswith(".png")])
    if a.continuo:
        print(f"Pasta: {outdir}  (modo continuo, {a.continuo}s)", flush=True)
        return continuous(outdir, counter, a.continuo)

    ids = {1: "F9", 2: "F8", 3: "F10"}
    for i, key in ids.items():
        if not user32.RegisterHotKey(None, i, MOD_NOREPEAT, VK[key]):
            sys.exit(f"Nao consegui registrar {key} (outro programa ja usa?).")
    metric = "auto"
    hwnd, title = find_game_window()
    print(f"Pasta: {outdir}")
    print(f"Janela: {title or 'ainda nao encontrada'}")
    print("F9 = print | F8 = trocar metrica | F10 = sair. Role a lista no jogo manualmente.")
    print(f"Metrica atual: {METRIC_NAMES[metric]}")
    msg = wt.MSG()
    try:
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message != WM_HOTKEY:
                continue
            if msg.wParam == 1:
                counter = snap(outdir, metric, counter)
            elif msg.wParam == 2:
                metric = METRICS[(METRICS.index(metric) + 1) % len(METRICS)]
                print(f"Metrica atual: {METRIC_NAMES[metric]}")
            elif msg.wParam == 3:
                break
    finally:
        for i in ids:
            user32.UnregisterHotKey(None, i)
    print(f"Fim. {counter} print(s) em {outdir}")


if __name__ == "__main__":
    main()
