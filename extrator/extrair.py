"""Le os prints do ranking "Stats" da Territory Battle e gera a participacao de cada membro.

So le imagens que ja estao na pasta. Nada aqui conversa com o jogo.

Uso (na pasta do tracker):
  .venv\\Scripts\\python extrator\\extrair.py capturas\\2026-12-12_fase3
  .venv\\Scripts\\python extrator\\extrair.py capturas\\2026-12-12_fase3 --tb 2026-12-10 --debug

Gera:
  data/participation/AAAA-MM-DD_faseN.json   dados da fase (o que a aba Participacao mostra)
  data/participation/index.json              lista de fases (o site nao consegue listar a pasta)
  capturas/<pasta>/relatorio.md             o que revisar antes de publicar (nomes que nao bateram etc.)
  capturas/<pasta>/resumo.txt               quem fez deploy completo, parcial e zero (pronto para o Discord)

Correcoes manuais: crie capturas/<pasta>/correcoes.json com {"nome lido pelo OCR": "Nome do membro"}
(ou null para descartar a linha) e rode de novo.
"""
import argparse
import collections
import datetime
import json
import os
import re
import statistics
import sys
import unicodedata
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT_DIR = os.path.join(ROOT, "data", "participation")
METRICS = ["gp_deployed", "gp_undeployed", "territory_points", "combat_missions", "waves", "special_missions"]
LABEL = {"gp_deployed": "GP deployed", "gp_undeployed": "PG nao mobilizado", "waves": "ondas concluidas",
         "territory_points": "territory points",
         "combat_missions": "combat missions", "special_missions": "special missions"}
IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp")


def load_json(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def save_json(p, obj):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.write("\n")


def fold(s):
    """minusculas, sem acento, espacos simples."""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s.lower()).strip()


def key(s):
    """forma de comparar nomes: sem acento, sem espaco nem pontuacao."""
    return re.sub(r"[^a-z0-9]", "", fold(s))


# ---------- membros e limites ----------

def load_members(cfg_ex, override=None):
    local = override or os.path.join(ROOT, "members.json")
    if os.path.exists(local):
        doc = load_json(local)
        src = "members.json local"
    else:
        with urllib.request.urlopen(cfg_ex["members_url"], timeout=30) as r:
            doc = json.load(r)
        src = cfg_ex["members_url"]
    members = doc.get("members") or []
    if not members:
        sys.exit("members.json sem membros. Rode o robo (update.py) pelo menos uma vez com a versao nova.")
    return members, src, doc.get("updated")


def thresholds():
    cfg = load_json(os.path.join(ROOT, "config.json"))
    p = cfg.get("participacao") or {}
    return float(p.get("verde_min_pct", 90)), float(p.get("amarelo_min_pct", 1))


def status(pct, verde, amarelo):
    if pct is None:
        return "sem_dado"
    if pct >= verde:
        return "completo"
    if pct >= amarelo or pct > 0:
        return "parcial"
    return "zero"


# ---------- OCR ----------

class Box:
    __slots__ = ("text", "score", "x0", "y0", "x1", "y1")

    def __init__(self, text, score, pts):
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        self.text, self.score = text.strip(), float(score)
        self.x0, self.x1, self.y0, self.y1 = min(xs), max(xs), min(ys), max(ys)

    cx = property(lambda s: (s.x0 + s.x1) / 2)
    cy = property(lambda s: (s.y0 + s.y1) / 2)
    h = property(lambda s: s.y1 - s.y0)

    def __repr__(self):
        return f"[{self.x0:.0f},{self.y0:.0f}-{self.x1:.0f},{self.y1:.0f}] {self.score:.2f} {self.text!r}"


_ENGINE = None


def ocr(path, min_score):
    global _ENGINE
    if _ENGINE is None:
        from rapidocr import RapidOCR
        _ENGINE = RapidOCR()
    r = _ENGINE(path)
    if r is None or r.txts is None:
        return []
    return [Box(t, s, b) for t, s, b in zip(r.txts, r.scores, r.boxes) if t.strip() and s >= min_score]


NUM_FIX = str.maketrans({"O": "0", "o": "0", "D": "0", "Q": "0", "I": "1", "l": "1", "|": "1", "!": "1",
                         "S": "5", "s": "5", "B": "8", "Z": "2", "z": "2", "G": "6"})


def parse_number(text):
    """'7,812,345' / '7.812.345' / '12.5M' / '3' -> int. Devolve (valor, aproximado) ou None."""
    t = text.strip().replace(" ", "").replace(" ", "")
    m = re.fullmatch(r"([0-9OoDQIl|!SsBZzG.,']+?)([kKmM]?)", t)
    if not m:
        return None
    body, suf = m.group(1), m.group(2).lower()
    digits = sum(c.isdigit() for c in body)
    if digits == 0 or digits / len(body.replace(",", "").replace(".", "").replace("'", "") or "x") < 0.6:
        return None
    body = body.translate(NUM_FIX)
    if suf:
        try:
            v = float(body.replace(",", "."))
        except ValueError:
            return None
        return int(round(v * (1000 if suf == "k" else 1_000_000))), True
    if not re.fullmatch(r"\d{1,3}([.,']\d{3})*|\d+", body):
        return None
    return int(re.sub(r"[.,']", "", body)), False


def metric_of_text(text, kw):
    f = fold(text)
    best = None
    for metric, words in kw.items():
        for w in words:
            if w in f and (best is None or len(w) > best[1]):
                best = (metric, len(w))
    return best[0] if best else None


def group_rows(boxes):
    if not boxes:
        return []
    mh = statistics.median(b.h for b in boxes) or 10
    rows = []
    for b in sorted(boxes, key=lambda b: b.cy):
        if rows and abs(b.cy - rows[-1]["cy"]) < 0.6 * mh:
            rows[-1]["boxes"].append(b)
            rows[-1]["cy"] = statistics.mean(x.cy for x in rows[-1]["boxes"])
        else:
            rows.append({"cy": b.cy, "boxes": [b]})
    for r in rows:
        r["boxes"].sort(key=lambda b: b.x0)
    return rows


class Matcher:
    def __init__(self, members, corrections, ok, minimum):
        from rapidfuzz import fuzz, process
        self.fuzz, self.process = fuzz, process
        self.names = [m["name"] for m in members]
        self.keys = [key(n) for n in self.names]
        self.corr = {key(k): v for k, v in corrections.items()}
        self.ok, self.min = ok, minimum

    def match(self, text):
        """-> (nome do membro ou None, nota 0-100, origem)"""
        k = key(text)
        if not k:
            return None, 0, "vazio"
        if k in self.corr:
            return self.corr[k], 100, "correcoes.json"
        raw = text.strip()
        if raw in self.names:
            return raw, 100, "exato"
        same = [n for n, kk in zip(self.names, self.keys) if kk == k]
        if len(same) == 1:
            return same[0], 100, "exato"
        if len(same) > 1:  # ex.: "hellothere" e "Hello There" sao membros diferentes
            best = max(same, key=lambda n: self.fuzz.ratio(raw.lower(), n.lower()))
            return best, round(self.fuzz.ratio(raw.lower(), best.lower())), "aproximado"
        hit = self.process.extractOne(k, self.keys, scorer=self.fuzz.ratio)
        if hit and hit[1] >= self.min:
            return self.names[hit[2]], round(hit[1]), "aproximado"
        return None, round(hit[1]) if hit else 0, "nao bateu"


def read_image(path, tag_metric, cfg_ex, matcher, debug_dir):
    boxes = ocr(path, cfg_ex["min_ocr_score"])
    kw = cfg_ex["metric_keywords"]
    headers = [(b, metric_of_text(b.text, kw)) for b in boxes]
    headers = [(b, m) for b, m in headers if m and parse_number(b.text) is None]
    head_ids = {id(b) for b, _ in headers}
    found = sorted({m for _, m in headers})
    # Uma metrica por print (a tela troca de ranking pelas setas); a etiqueta do arquivo manda.
    columns = None
    if tag_metric:
        single = tag_metric
    elif len(found) == 1:
        single = found[0]
    elif len(found) > 1:
        # varias metricas na mesma tela: cada numero vai para o cabecalho mais proximo na horizontal
        single = None
        columns = {}
        for b, m in headers:
            columns.setdefault(m, b.cx)
    else:
        single = None

    rows_out, skipped = [], []
    for row in group_rows([b for b in boxes if id(b) not in head_ids]):
        nums, texts = [], []
        for b in row["boxes"]:
            n = parse_number(b.text)
            (nums if n is not None else texts).append((b, n))
        texts = [(b, n) for b, n in texts if re.search(r"[A-Za-z0-9]", b.text)]
        if not texts or not nums:
            skipped.append(" | ".join(b.text for b in row["boxes"]))
            continue
        # o nome e o texto que melhor bate com um membro (a linha pode ter cargo, etc.)
        cands = [(matcher.match(b.text), b) for b, _ in texts]
        joined = " ".join(b.text for b, _ in texts)
        cands.append((matcher.match(joined), None))
        (name, score, how), nb = max(cands, key=lambda c: (c[0][0] is not None, c[0][1]))
        if name is None:  # sem membro: mostra no relatorio o texto mais longo da linha
            nb = max((b for b, _ in texts), key=lambda b: len(b.text))
        ocr_name = nb.text if nb else joined
        name_x = nb.x0 if nb else texts[0][0].x0
        vals = [(b, n) for b, n in nums if b.x0 > name_x]  # o numero a esquerda do nome e a posicao no ranking
        if not vals:
            skipped.append(" | ".join(b.text for b in row["boxes"]))
            continue
        entry = {"ocr_name": ocr_name, "name": name, "score": score, "how": how, "values": {}, "approx": []}
        if columns:
            for b, (v, approx) in vals:
                m = min(columns, key=lambda c: abs(columns[c] - b.cx))
                entry["values"][m] = v
                if approx:
                    entry["approx"].append(m)
        elif single:
            b, (v, approx) = vals[-1]  # o valor da metrica fica na ponta direita da linha
            entry["values"][single] = v
            if approx:
                entry["approx"].append(single)
        rows_out.append(entry)

    if debug_dir:
        os.makedirs(debug_dir, exist_ok=True)
        with open(os.path.join(debug_dir, os.path.basename(path) + ".txt"), "w", encoding="utf-8") as f:
            f.write(f"metrica: etiqueta={tag_metric} cabecalhos={found} colunas={columns}\n\n== caixas do OCR ==\n")
            f.writelines(f"{b}\n" for b in boxes)
            f.write("\n== linhas aproveitadas ==\n")
            f.writelines(f"{json.dumps(r, ensure_ascii=False)}\n" for r in rows_out)
            f.write("\n== linhas ignoradas ==\n")
            f.writelines(f"{s}\n" for s in skipped)
    detected = tag_metric or (single if single else ("varias: " + ", ".join(found) if found else None))
    return rows_out, detected


# ---------- tela "Estatisticas da Batalha por Territorio" (um cartao por membro) ----------

FRACTION = re.compile(r"(\d+)\s*/\s*(\d+)")


def read_cards(path, cfg_ex, matcher, debug_dir):
    """Le o layout real do jogo: cada membro e um cartao com Pontos de Territorio, PG nao mobilizado,
    Missoes de Combate (x/y) e Ondas Concluidas (x/y). Devolve None se a tela nao for essa."""
    boxes = ocr(path, cfg_ex["min_ocr_score"])
    f = {id(b): fold(b.text) for b in boxes}
    anchors = [b for b in boxes if "pontos de territ" in f[id(b)] and "fase" not in f[id(b)]
               and not re.search(r"\d", b.text)]
    if not anchors:
        return None
    total = next((parse_number(b.text.split(":")[-1]) for b in boxes if "total de pg" in f[id(b)] or
                  "otal de pg" in f[id(b)]), None)
    labels = ("pontos de territ", "nao mobilizado", "missoes de combate", "ondas conclu", "missoes especiais",
              "acoes clandestinas")

    def below(lab, want):
        """valor logo abaixo de um rotulo, na mesma coluna"""
        cands = [b for b in boxes if b is not lab and lab.y1 - 6 <= b.y0 <= lab.y1 + 2.5 * lab.h
                 and b.x0 < lab.x1 and b.x1 > lab.x0 - 0.3 * (lab.x1 - lab.x0)]
        for b in sorted(cands, key=lambda b: b.y0):
            v = want(b.text)
            if v is not None:
                return v
        return None

    num = lambda t: (parse_number(t) or (None,))[0]
    frac = lambda t: int(FRACTION.search(t).group(1)) if FRACTION.search(t) else None
    rows_out, skipped = [], []
    for A in anchors:
        lw = A.x1 - A.x0
        undep_lab = next((b for b in boxes if "nao mobilizado" in f[id(b)] and "total" not in f[id(b)]
                          and abs(b.cy - A.cy) < A.h and b.x0 > A.x1), None)
        names = [b for b in boxes if A.x0 - 3.6 * lw < b.x0 and b.x1 < A.x0 - 10
                 and A.y0 - 1.5 * A.h <= b.y0 <= A.y1 + 0.3 * A.h
                 and parse_number(b.text) is None and not any(l in f[id(b)] for l in labels)
                 and re.search(r"[A-Za-z0-9]", b.text)]
        if not names:
            skipped.append(f"cartao sem nome perto de {A}")
            continue
        nb = min(names, key=lambda b: b.y0)
        name, score, how = matcher.match(nb.text)
        entry = {"ocr_name": nb.text, "name": name, "score": score, "how": how, "values": {}, "approx": []}
        tp = below(A, num)
        if tp is not None:
            entry["values"]["territory_points"] = tp
        if undep_lab is not None:
            # o jogo as vezes mostra negativo (ex.: -1.506) quando o GP caiu depois do deploy: conta como 0
            ud = below(undep_lab, lambda t: 0 if re.fullmatch(r"\s*[-−]\s*[\d.,]+\s*", t) else num(t))
            if ud is not None:
                entry["values"]["gp_undeployed"] = ud
        lower = [b for b in boxes if A.y1 < b.y0 < A.y1 + 6 * A.h]
        cm_lab = next((b for b in lower if "missoes de combate" in f[id(b)]), None)
        wv_lab = next((b for b in lower if "ondas conclu" in f[id(b)]), None)
        if cm_lab is not None:
            v = below(cm_lab, frac)
            if v is not None:
                entry["values"]["combat_missions"] = v
        if wv_lab is not None:
            v = below(wv_lab, frac)
            if v is not None:
                entry["values"]["waves"] = v
        if entry["values"]:
            rows_out.append(entry)
        else:
            skipped.append(f"{nb.text}: cartao cortado, sem valores")
    if debug_dir:
        os.makedirs(debug_dir, exist_ok=True)
        with open(os.path.join(debug_dir, os.path.basename(path) + ".txt"), "w", encoding="utf-8") as fh:
            fh.write(f"layout: cartoes ({len(anchors)}) total PG nao mobilizado: {total}\n\n== caixas ==\n")
            fh.writelines(f"{b}\n" for b in boxes)
            fh.write("\n== cartoes ==\n")
            fh.writelines(f"{json.dumps(r, ensure_ascii=False)}\n" for r in rows_out)
            fh.write("\n== ignorados ==\n")
            fh.writelines(f"{x}\n" for x in skipped)
    return rows_out, "cartoes", (total[0] if total else None)


# ---------- principal ----------

def parse_folder(folder):
    m = re.search(r"(\d{4}-\d{2}-\d{2})_fase(\d+)", os.path.basename(os.path.normpath(folder)))
    if not m:
        sys.exit("A pasta precisa se chamar AAAA-MM-DD_faseN (ex.: capturas/2026-12-12_fase3).")
    return m.group(1), int(m.group(2))


def rebuild_index():
    items = []
    for fn in sorted(os.listdir(OUT_DIR)):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}_fase\d+\.json", fn):
            continue
        d = load_json(os.path.join(OUT_DIR, fn))
        items.append({"file": fn, "tb": d.get("tb"), "tb_id": d.get("tb_id"), "phase": d.get("phase"),
                      "date": d.get("date")})
    items.sort(key=lambda x: (x["tb_id"] or "", x["phase"] or 0))
    save_json(os.path.join(OUT_DIR, "index.json"), {"updated": now(), "phases": items})


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main():
    ap = argparse.ArgumentParser(description="Extrai a participacao da TB dos prints do ranking Stats.")
    ap.add_argument("pasta", help="capturas/AAAA-MM-DD_faseN")
    ap.add_argument("--tb", help="data de inicio da TB (AAAA-MM-DD); padrao: data da pasta menos (fase-1) dias")
    ap.add_argument("--tb-nome", default="ROTE", help="nome da TB (padrao ROTE)")
    ap.add_argument("--debug", action="store_true", help="grava o que o OCR leu em <pasta>/_debug/")
    ap.add_argument("--membros", help="outro arquivo members.json (padrao: o da pasta do tracker ou o do site)")
    a = ap.parse_args()

    folder = os.path.abspath(a.pasta)
    date, phase = parse_folder(folder)
    tb_id = a.tb or (datetime.date.fromisoformat(date) - datetime.timedelta(days=phase - 1)).isoformat()
    cfg_ex = load_json(os.path.join(HERE, "config_extrator.json"))
    members, members_src, members_updated = load_members(cfg_ex, a.membros)
    corr_path = os.path.join(folder, "correcoes.json")
    corrections = load_json(corr_path) if os.path.exists(corr_path) else {}
    matcher = Matcher(members, corrections, cfg_ex["match_ok"], cfg_ex["match_min"])
    verde, amarelo = thresholds()

    images = sorted(f for f in os.listdir(folder) if f.lower().endswith(IMG_EXT))
    if not images:
        sys.exit(f"Nenhuma imagem em {folder}")
    tags = cfg_ex["file_tags"]
    seen = collections.defaultdict(lambda: collections.defaultdict(list))  # nome -> metrica -> [(valor, img)]
    info = {}  # nome -> como foi reconhecido
    unmatched, per_image, rows_total, approx_seen, guild_undeployed = [], [], 0, {}, []
    for i, fn in enumerate(images, 1):
        tag = re.match(r"([a-z]+)_", fn.lower())
        tag_metric = tags.get(tag.group(1)) if tag else None
        print(f"[{i}/{len(images)}] {fn}", flush=True)
        dbg = os.path.join(folder, "_debug") if a.debug else None
        res = read_cards(os.path.join(folder, fn), cfg_ex, matcher, dbg)
        if res is not None:
            rows, detected, tot = res
            if tot:
                guild_undeployed.append(tot)
        else:
            rows, detected = read_image(os.path.join(folder, fn), tag_metric, cfg_ex, matcher, dbg)
        per_image.append((fn, detected, len(rows)))
        for r in rows:
            rows_total += 1
            if r["name"] is None:
                unmatched.append((fn, r))
                continue
            for m, v in r["values"].items():
                seen[r["name"]][m].append((v, fn, m in r["approx"]))
            if r["how"] == "aproximado":
                approx_seen.setdefault((r["ocr_name"], r["name"]), r["score"])
            prev = info.get(r["name"])
            if prev is None or r["score"] > prev["score"]:
                info[r["name"]] = {"ocr_name": r["ocr_name"], "score": r["score"], "how": r["how"]}

    metrics_found = sorted({m for d in seen.values() for m in d}, key=METRICS.index)
    if "gp_undeployed" in metrics_found and "gp_deployed" not in metrics_found:
        metrics_found.insert(0, "gp_deployed")
    conflicts, dupes, out_members = [], 0, []
    for mem in members:
        n = mem["name"]
        row = {"name": n, "gp_total": mem.get("gp")}
        for m in METRICS:
            obs = seen.get(n, {}).get(m, [])
            if not obs:
                row[m] = None
                continue
            vals = collections.Counter(v for v, _, _ in obs)
            dupes += len(obs) - 1
            if len(vals) > 1:
                conflicts.append((n, m, obs))
            top = vals.most_common()
            # a leitura que mais se repete entre os prints vence; empate fica com o maior valor
            row[m] = max(v for v, c in top if c == top[0][1])
        if row["gp_deployed"] is None and row["gp_undeployed"] is not None and row["gp_total"]:
            # a tela mostra o que SOBROU; o usado e o GP total (hoje) menos o que sobrou
            row["gp_deployed"] = max(0, row["gp_total"] - row["gp_undeployed"])
        gd, gt = row["gp_deployed"], row["gp_total"]
        row["pct"] = round(100 * gd / gt, 1) if gd is not None and gt else (0.0 if gd == 0 else None)
        row["status"] = status(row["pct"], verde, amarelo) if "gp_deployed" in metrics_found else "sem_dado"
        fixed = [o for (o, nn) in approx_seen if nn == n]
        if fixed:
            row["ocr_name"] = fixed[0]
        out_members.append(row)
    # quem nao apareceu no ranking de GP deployed: no ranking completo isso so acontece se o print faltou
    missing = [r["name"] for r in out_members if "gp_deployed" in metrics_found and r["gp_deployed"] is None]

    doc = {
        "tb": a.tb_nome, "tb_id": tb_id, "phase": phase, "date": date, "generated": now(),
        "guild": load_json(os.path.join(ROOT, "config.json")).get("guild_name"),
        "gp_source": {"from": "members.json (swgoh-comlink)", "updated": members_updated},
        "metrics": metrics_found, "images": len(images),
        "guild_gp_undeployed": collections.Counter(guild_undeployed).most_common(1)[0][0] if guild_undeployed else None,
        "members": sorted(out_members, key=lambda r: r["name"].lower()),
    }
    out_path = os.path.join(OUT_DIR, f"{date}_fase{phase}.json")
    save_json(out_path, doc)
    rebuild_index()

    # ---- resumo para o Discord ----
    groups = collections.defaultdict(list)
    for r in doc["members"]:
        groups[r["status"]].append(r)
    fmt_pct = lambda r: f" ({r['pct']:.0f}%)" if r["pct"] is not None else ""
    # o resumo sai em ingles: e para o Discord da guilda
    lines = [f"📊 **{a.tb_nome} TB (started {tb_id}), phase {phase}: deploy check**", ""]
    for st, icon, title in (("completo", "🟢", "Full deploy"), ("parcial", "🟡", "Partial"),
                            ("zero", "🔴", "Zero deploy"), ("sem_dado", "⚪", "No data")):
        rs = sorted(groups[st], key=lambda r: (r["pct"] or 0, r["name"].lower()))
        if rs:
            lines.append(f"{icon} {title} ({len(rs)}): " + ", ".join(r["name"] + (fmt_pct(r) if st == "parcial" else "") for r in rs))
    resumo = "\n".join(lines) + "\n"
    with open(os.path.join(folder, "resumo.txt"), "w", encoding="utf-8") as f:
        f.write(resumo)

    # ---- relatorio de revisao ----
    rep = [f"# Revisao: {os.path.basename(folder)}", "",
           f"- TB: {a.tb_nome} {tb_id}, fase {phase}. Gerado em {doc['generated']}.",
           f"- Membros (GP total): {members_src}, atualizado em {members_updated}. {len(members)} membros.",
           f"- {len(images)} imagem(ns), {rows_total} linha(s) lidas, {dupes} repeticao(oes) removidas entre prints.",
           f"- Metricas encontradas: {', '.join(LABEL[m] for m in metrics_found) or 'nenhuma'}.",
           f"- Limites: verde >= {verde:g}%, amarelo >= {amarelo:g}%, vermelho 0.", ""]
    lost = [m for m in METRICS if m not in metrics_found]
    if lost:
        rep += ["## Metricas sem dado", "", "Nenhum print trouxe: " + ", ".join(LABEL[m] for m in lost) +
                ". Se o print existe, renomeie com o prefixo (gp_, tp_, cm_, sm_) ou ajuste config_extrator.json.", ""]
    rep += ["## Imagens", "", "| Arquivo | Metrica | Linhas |", "|---|---|---|"]
    rep += [f"| {fn} | {d or '**nao identificada**'} | {n} |" for fn, d, n in per_image]
    rep.append("")
    approx = sorted(approx_seen.items(), key=lambda x: x[1])
    if approx:
        rep += ["## Nomes corrigidos por aproximacao (confira)", "", "| Lido no print | Virou | Nota |", "|---|---|---|"]
        rep += [f"| {o} | {n} | {sc}{' ⚠️' if sc < cfg_ex['match_ok'] else ''} |" for (o, n), sc in approx]
        rep += ["", "Se alguma troca estiver errada, corrija em correcoes.json e rode de novo.", ""]
    if unmatched:
        rep += ["## Linhas que nao bateram com nenhum membro", "", "| Imagem | Lido no print | Valores |", "|---|---|---|"]
        rep += [f"| {fn} | {r['ocr_name']} | {r['values']} |" for fn, r in unmatched]
        rep += ["", 'Para aproveitar, acrescente em correcoes.json: {"nome lido": "Nome do membro"}.', ""]
    if conflicts:
        rep += ["## Valores diferentes para o mesmo membro", "", "| Membro | Metrica | Leituras (valor, imagem) | Usado |", "|---|---|---|---|"]
        for n, m, obs in conflicts:
            used = next(r[m] for r in out_members if r["name"] == n)
            rep.append(f"| {n} | {LABEL[m]} | {', '.join(f'{v} ({fn})' for v, fn, _ in obs)} | {used} |")
        rep.append("")
    approx_vals = [(n, m) for n, d in seen.items() for m, obs in d.items() if any(x[2] for x in obs)]
    if approx_vals:
        rep += ["## Valores abreviados (K/M) no print, portanto aproximados", ""]
        rep += [f"- {n}: {LABEL[m]}" for n, m in approx_vals] + [""]
    if missing:
        rep += [f"## Membros que nao apareceram no ranking de GP deployed ({len(missing)})", "",
                "Pode faltar um print (inicio ou fim da lista) ou o nome nao foi lido. Ficam como ⚪ sem dado.", ""]
        rep += [f"- {n}" for n in missing] + [""]
    rep += ["## Resumo", "", "```", resumo.rstrip(), "```", ""]
    with open(os.path.join(folder, "relatorio.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(rep))

    print()
    print(resumo)
    print(f"Gravado: {os.path.relpath(out_path, ROOT)}")
    print(f"Revise:  {os.path.join(folder, 'relatorio.md')}"
          f"  ({len(unmatched)} sem membro, {len(approx)} aproximados, {len(conflicts)} conflitos, {len(missing)} ausentes)")


if __name__ == "__main__":
    main()
