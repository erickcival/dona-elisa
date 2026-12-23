#!/usr/bin/env python3
"""Robot del centro de control (corre en GitHub Actions al abrir un issue "[control] ...").

Lee el bloque ```json``` del issue: {"estados": {slug: estado}, "precios": {slug: precio|null},
"compradores": {slug: {"t": milisegundos, "c": "texto cifrado"}}} y actualiza estado.json, precios.json y
compradores.json. Los compradores llegan cifrados desde el teléfono (AES-GCM): el robot no puede leerlos,
solo guarda el más reciente de cada artículo. Escribe un resumen en $RESUMEN para comentarlo en el issue.
También cambia textos y orden de fotos: {"fichas": {slug: {descripcion, detalles, fotos}}} → fichas.json.
Y agrega artículos: {"nuevo": {id, titulo, categoria, precio, descripcion, detalles, unidades}} más las
fotos adjuntas en el issue; quedan en nuevos.json + img/ y se rehace la página.
Nunca ejecuta nada del texto del issue: solo lo parsea como JSON y valida cada valor.
"""
import json, os, re, sys
from pathlib import Path

ESTADOS = {"disponible": "Disponible", "apartado": "Apartado", "vendido": "Vendido", "pausado": "En pausa"}
resumen = Path(os.environ.get("RESUMEN", "/tmp/resumen.md"))

ev = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
body = (ev.get("issue") or {}).get("body") or ""
m = re.search(r"```json\s*(\{.*?\})\s*```", body, re.S)
if not m:
    resumen.write_text("No encontré cambios en este issue (falta el bloque de datos). No se modificó nada.")
    sys.exit(1)
try:
    cambios = json.loads(m.group(1))
    assert isinstance(cambios, dict)
except Exception:
    resumen.write_text("Los datos del issue no son válidos. No se modificó nada.")
    sys.exit(1)

cat = {a["slug"]: a for a in json.loads(Path("catalogo.json").read_text())["articulos"]}
est = json.loads(Path("estado.json").read_text()) if Path("estado.json").exists() else {"estados": {}}
est.setdefault("estados", {})
precios = json.loads(Path("precios.json").read_text()) if Path("precios.json").exists() else {}
fmt = lambda n: f"${n:,.0f}"
hechos, avisos = [], []

for slug, e in (cambios.get("estados") or {}).items():
    if slug not in cat:
        avisos.append(f"- `{slug}`: ese artículo no existe"); continue
    if e not in ESTADOS:
        avisos.append(f"- {cat[slug]['titulo']}: estado no válido"); continue
    if e == "disponible":
        est["estados"].pop(slug, None)
    else:
        est["estados"][slug] = e
    hechos.append(f"- {cat[slug]['titulo']}: **{ESTADOS[e]}**")

for slug, p in (cambios.get("precios") or {}).items():
    if slug not in cat:
        avisos.append(f"- `{slug}`: ese artículo no existe"); continue
    lista = cat[slug].get("precio_lista")
    if p is None:                       # volver al precio original
        if lista is None:
            precios.pop(slug, None)
        else:
            precios[slug] = lista
        hechos.append(f"- {cat[slug]['titulo']}: precio de vuelta a **{fmt(lista) if lista else 'a consultar'}**")
        continue
    try:
        p = round(float(p), 2)
        assert 0 < p < 10_000_000
    except Exception:
        avisos.append(f"- {cat[slug]['titulo']}: precio no válido"); continue
    precios[slug] = int(p) if p == int(p) else p
    hechos.append(f"- {cat[slug]['titulo']}: precio **{fmt(p)}**")

comp = json.loads(Path("compradores.json").read_text()) if Path("compradores.json").exists() else {}
n_comp = 0
for slug, r in (cambios.get("compradores") or {}).items():
    if slug not in cat:
        avisos.append(f"- `{slug}`: ese artículo no existe"); continue
    try:
        t, c = int(r["t"]), str(r["c"])
        assert 0 < t and 0 < len(c) <= 20000 and re.fullmatch(r"[A-Za-z0-9+/=_-]+", c)
    except Exception:
        avisos.append(f"- {cat[slug]['titulo']}: datos de comprador no válidos"); continue
    if t >= int((comp.get(slug) or {}).get("t", 0)):
        comp[slug] = {"t": t, "c": c}
    n_comp += 1
if n_comp:
    hechos.append(f"- Compradores actualizados en {n_comp} artículo(s) (cifrados 🔒)")

corto = lambda v, m: " ".join(str(v or "").split())[:m]
fichas = json.loads(Path("fichas.json").read_text()) if Path("fichas.json").exists() else {}
n_fichas = 0
for slug, f in (cambios.get("fichas") or {}).items():
    if slug not in cat:
        avisos.append(f"- `{slug}`: ese artículo no existe"); continue
    t, ok = cat[slug]["titulo"], {}
    if not isinstance(f, dict):
        avisos.append(f"- {t}: datos no válidos"); continue
    if isinstance(f.get("descripcion"), str):
        ok["descripcion"] = corto(f["descripcion"], 700)
    if isinstance(f.get("detalles"), list):
        ok["detalles"] = [d for d in (corto(x, 120) for x in f["detalles"][:10]) if d]
    if "fotos" in f:   # solo se acepta reordenar las fotos que el artículo ya tiene
        if isinstance(f["fotos"], list) and all(isinstance(x, str) for x in f["fotos"]) and sorted(f["fotos"]) == sorted(cat[slug]["_img"]):
            ok["fotos"] = f["fotos"]
        else:
            avisos.append(f"- {t}: las fotos cambiaron mientras editabas; vuelve a ordenarlas")
    if not ok:
        continue
    fichas.setdefault(slug, {}).update(ok)
    n_fichas += 1
    hechos.append(f"- {t}: " + " y ".join(n for k, n in (("descripcion", "descripción"), ("detalles", "detalles"), ("fotos", "orden de fotos")) if k in ok))

MAX_FOTOS = 10


def bajar_fotos(texto):
    """Baja solo adjuntos subidos a GitHub (nunca otra dirección). Devuelve (imágenes, cuántas fallaron)."""
    import io, urllib.request
    from PIL import Image
    try:
        from pillow_heif import register_heif_opener
        register_heif_opener()
    except ImportError:
        pass
    base = os.environ.get("ADJUNTOS", "https://github.com/user-attachments/assets/")   # ADJUNTOS: solo para pruebas
    urls = list(dict.fromkeys(re.findall(re.escape(base) + r"[0-9a-fA-F-]{36}", texto)))[:MAX_FOTOS]
    ims, fallas = [], 0
    for u in urls:
        try:
            with urllib.request.urlopen(u, timeout=60) as resp:
                dato = resp.read(30_000_001)
            assert len(dato) <= 30_000_000
            im = Image.open(io.BytesIO(dato)); im.load()
            ims.append(im)
        except Exception as e:
            print("Foto no usable:", u, e); fallas += 1
    return ims, fallas


def agregar(n):
    """Valida la ficha, guarda las fotos y publica. Devuelve el título, o None si no se agregó."""
    if not isinstance(n, dict):
        avisos.append("- Artículo nuevo: datos no válidos"); return
    titulo = corto(n.get("titulo"), 90)
    ident = str(n.get("id") or "")
    if len(titulo) < 3 or not re.fullmatch(r"[a-z0-9]{8,40}", ident):
        avisos.append("- Artículo nuevo: falta el nombre"); return
    if any(a.get("id") == ident for a in cat.values()):
        avisos.append(f"- {titulo}: ya estaba agregado, no se repitió"); return
    precio = n.get("precio")
    if precio is not None:
        try:
            precio = round(float(precio), 2); assert 0 < precio < 10_000_000
            precio = int(precio) if precio == int(precio) else precio
        except Exception:
            avisos.append(f"- {titulo}: precio no válido, no se agregó"); return
    try:
        unidades = min(max(int(n.get("unidades") or 1), 1), 99)
    except Exception:
        unidades = 1
    ims, fallas = bajar_fotos(body)
    if not ims:
        avisos.append(f"- {titulo}: **no se agregó porque no encontré fotos**. Vuelve al centro de control, toca "
                      "«Abrir GitHub» otra vez y adjunta las fotos antes de tocar Create"); return
    import build
    categorias = json.loads(Path("catalogo.json").read_text())["categorias"]
    base = build.slugify(titulo)[:60].strip("-") or "articulo"
    slug, k = base, 2
    while slug in cat or Path("a", slug).exists():
        slug, k = f"{base}-{k}", k + 1
    build.IMG = Path("img").resolve()
    fotos = []
    for i, im in enumerate(ims, 1):
        build.guardar_foto(im, f"{slug}-{i}"); fotos.append(f"{slug}-{i}")
    detalles = n.get("detalles") if isinstance(n.get("detalles"), list) else []
    art = {"slug": slug, "id": ident, "titulo": titulo,
           "categoria": n.get("categoria") if n.get("categoria") in categorias else "Otros",
           "precio": precio, "descripcion": corto(n.get("descripcion"), 700),
           "detalles": [d for d in (corto(x, 120) for x in detalles[:10]) if d], "_img": fotos}
    if unidades > 1:
        art.update(por_unidad=True, unidades=unidades)
    build.rehacer_paginas(".", art)
    cfg = json.loads(Path("catalogo.json").read_text())["config"]
    hechos.append(f"- Artículo nuevo: **{titulo}** ({fmt(precio) if precio else 'precio a consultar'}, {len(fotos)} foto(s)) → {cfg['url']}a/{slug}/")
    if fallas:
        avisos.append(f"- {titulo}: {fallas} foto(s) no se pudieron leer")


est["estados"] = dict(sorted(est["estados"].items()))
Path("estado.json").write_text(json.dumps(est, ensure_ascii=False, indent=2) + "\n")
Path("precios.json").write_text(json.dumps(dict(sorted(precios.items())), ensure_ascii=False, indent=2) + "\n")
Path("compradores.json").write_text(json.dumps(dict(sorted(comp.items())), indent=1) + "\n")

if n_fichas:
    Path("fichas.json").write_text(json.dumps(dict(sorted(fichas.items())), ensure_ascii=False, indent=1) + "\n")
    import build
    build.rehacer_paginas(".")

if cambios.get("nuevo"):   # después de guardar estados y precios, porque la página se rehace con ellos
    agregar(cambios["nuevo"])

txt = ("✅ Cambios aplicados. La página se actualiza en ~1 minuto y el PDF en ~2.\n\n" + "\n".join(hechos)
       if hechos else "No se aplicó ningún cambio.")
if avisos:
    txt += "\n\n⚠️ No se aplicaron:\n" + "\n".join(avisos)
resumen.write_text(txt)
print(txt)
