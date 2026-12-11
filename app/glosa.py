"""Avisos sobre palabras que el OCR probablemente cortó o dañó, con la corrección sugerida.

Ejemplo: «SERV CIO» (le faltó una I) -> sugiere «SERVICIO». Nunca cambia el texto leído: solo
anota y sugiere; la persona decide en «Validar». Usa el diccionario español de `pyspellchecker`
(solo Python); si no está instalado, no avisa nada.

Qué detecta:
- Palabra partida en dos: «SERV CIO», «SERVICI O», «ASESOR IA» (se unen si la unión, o la unión con
  una letra de diferencia, es una palabra conocida y al menos un pedazo no lo es).
- Caracteres mal codificados: «FACTURACIÃ“N», «AÃ‘O», «DIRECCIÃ³N» (la «Ó», «Ñ», «ó» de un archivo
  UTF-8 leído como Windows-1252) se reparan de forma exacta; si solo queda una «Ã» suelta («ACIÃN») se prueban
  las vocales acentuadas y la Ñ y se elige la que forma una palabra conocida. También se avisan los caracteres
  de control, invisibles y el símbolo de reemplazo «�».
No detecta: errores en palabras completas (no se corrige «CASA» por «CAZA»), ni nombres propios.
"""
import re
import unicodedata

try:
    from spellchecker import SpellChecker
except ImportError:  # sin la librería la app sigue; solo no hay sugerencias
    SpellChecker = None

WORD = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñÃ]+")
# Palabras de facturas que el diccionario general no trae (plurales, términos comerciales)
EXTRA = set("""servicios consultoria consultorias honorarios alquileres mantenimientos asesorias capacitacion capacitaciones
comision comisiones suscripcion suscripciones licencia licencias soles dolares impuesto impuestos gastos gasto equipos
materiales productos repuestos insumos transporte flete fletes pasajes hospedaje alimentacion movilidad publicidad
telefonia internet cable energia agua limpieza vigilancia seguridad contrato contratos periodo mensual mensuales anual
unidad unidades gratuita gratuito exonerado inafecto gravado operacion operaciones facturacion cuota cuotas servicio
proveedor cliente receptor emisor direccion urbanizacion avenida jirones calle""".split())
ACENTUABLES = "ÁÉÍÓÚÑ"
SOSPECHOSO = re.compile("[ÃÂ\uFFFD\u0080-\u009F\u200B-\u200F\u2028\u2029\uFEFF\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
MOJIBAKE = re.compile("[ÃÂ][\u0080-\u00BF\u0152\u0153\u0160\u0161\u0178\u017D\u017E\u0192\u02C6\u02DC"
                      "\u2013\u2014\u2018-\u201E\u2020-\u2022\u2026\u2030\u2039\u203A\u20AC\u2122]")
INVISIBLE = re.compile("[\u0080-\u009F\u200B-\u200F\u2028\u2029\uFEFF\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
TOKEN = re.compile(r"\S+")
BORDE = ".,;:()[]\"'"
_spell = None
_index = None


def _fold(w):
    return "".join(c for c in unicodedata.normalize("NFD", w) if unicodedata.category(c) != "Mn").lower()


def _load():
    global _spell, _index
    if _index is None and SpellChecker is not None:
        _spell = SpellChecker(language="es", distance=1)
        _index = {}
        for w, n in _spell.word_frequency.dictionary.items():
            f = _fold(w)
            if f not in _index or n > _index[f][0]:
                _index[f] = (n, w)
    return _index


def _known(word, extra):
    f = _fold(word)
    if f in extra or f in EXTRA or f in _index:
        return True
    # plurales y femeninos: «servicios», «asesorías»
    return len(f) > 3 and any(f[:-len(s)] in _index or f[:-len(s)] in extra for s in ("s", "es") if f.endswith(s))


def _fit(original, suggested):
    """Mismo estilo de mayúsculas que el original."""
    return suggested.upper() if original.isupper() else suggested.capitalize() if original[:1].isupper() else suggested


def _joined(joined, extra, exacto=False):
    """Palabra completa que corresponde a la unión de dos pedazos, o None.
    `exacto`: solo si la unión es exactamente una palabra conocida (sin una letra de diferencia)."""
    f = _fold(joined)
    if f in _index:
        return _index[f][1]
    if f in EXTRA or f in extra:
        return f
    if len(f) < 6 or _known(joined, extra):  # ya es una palabra válida («cuotas», «servicios»): nada que sugerir
        return None
    if exacto:
        return None
    best = None
    for c in _spell.candidates(f) or ():  # una letra de diferencia (distancia 1)
        if c != f and c in _spell and _spell.word_usage_frequency(c) > 2e-6 and abs(len(c) - len(f)) <= 1:
            if best is None or _spell.word_frequency[c] > _spell.word_frequency[best]:
                best = c
    return best


def _recodificar(m):
    """«Ã“» -> «Ó»: los bytes de un carácter UTF-8 que se leyeron como Windows-1252."""
    try:
        raw = bytes(ord(c) if ord(c) < 256 else c.encode("cp1252")[0] for c in m.group(0))
        return raw.decode("utf-8")
    except (UnicodeDecodeError, UnicodeEncodeError):
        return m.group(0)


def _caracteres(text, extra, nombre):
    """Sugerencias por caracteres mal codificados o ilegibles. Devuelve ([sugerencias], {tramos ya tratados})."""
    out, hechos = [], []
    for m in TOKEN.finditer(text):
        tok = m.group(0)
        if not SOSPECHOSO.search(tok):
            continue
        core = tok.strip(BORDE)
        if not core:
            continue
        fixed = MOJIBAKE.sub(_recodificar, core)
        fixed = INVISIBLE.sub("", fixed)
        motivo = "carácter mal codificado"
        resto = [c for c in core if c.isascii() and c.isalpha()]
        if resto and all(c.isupper() for c in resto):  # «DIRECCIÃ³N» -> «DIRECCIÓN», no «DIRECCIóN»
            fixed = fixed.upper()
        if re.search("[ÃÂ\uFFFD]", fixed) and len(resto) >= 2:  # quedó un carácter suelto: se prueba qué letra completa una palabra
            best = None
            mayus = bool(resto) and all(c.isupper() for c in resto)
            for ch in (ACENTUABLES if mayus else ACENTUABLES.lower()):
                cand = re.sub("[ÃÂ\uFFFD]", ch, fixed, count=1)
                if not re.search("[ÃÂ\uFFFD]", cand) and _load() is not None and _known(cand, extra) and (
                        best is None or _index.get(_fold(cand), (0,))[0] > _index.get(_fold(best), (0,))[0]):
                    best = cand
            if best is None:  # terminaciones muy frecuentes aunque la palabra no esté en el diccionario
                for pat, rep in (("(?i:(?<=[a-z]i)Ã(?=n\\b))", "Ó" if mayus else "ó"), ("(?i:(?<=[a-z])Ã(?=a\\b))", "Í" if mayus else "í")):
                    guess = re.sub(pat, rep, fixed, count=1)
                    if guess != fixed:
                        best, motivo = guess, "carácter mal codificado (terminación habitual)"
                        break
            if best is None:
                fixed, motivo = re.sub("[ÃÂ\uFFFD]", "", fixed), "carácter ilegible: revisa la palabra"
            else:
                fixed = best
        elif re.search("[ÃÂ\uFFFD]", fixed):  # símbolo suelto sin letras: no hay nada que adivinar
            fixed, motivo = re.sub("[ÃÂ\uFFFD]", "", fixed), "carácter ilegible"
            if not fixed:
                hechos.append((m.start(), m.end()))
                out.append({"texto": core, "sugerencia": "", "motivo": motivo})
                continue
        hechos.append((m.start(), m.end()))
        if fixed != core:
            out.append({"texto": core, "sugerencia": fixed, "motivo": motivo})
    return out, hechos


def aprendidas(text, extra, pares, confusiones, ya=()):
    """Sugerencias que salen de TUS correcciones anteriores: la misma palabra mal leída que ya corregiste, o una
    confusión de un carácter que corregiste al menos 2 veces y que da una palabra conocida."""
    out, vistos = [], set(ya)
    for m in TOKEN.finditer(text or ""):
        w = m.group(0).strip(BORDE)
        if not w or w in vistos:
            continue
        hit = (pares or {}).get(w)
        if hit and hit[0] != w:
            out.append({"texto": w, "sugerencia": hit[0], "motivo": f"ya la corregiste antes ({hit[1]} {'vez' if hit[1] == 1 else 'veces'})"})
            vistos.add(w)
            continue
        if confusiones and len(w) >= 4 and not _known(w, extra):
            cand = {w[:i] + b + w[i + 1:] for i, c in enumerate(w) for k, n in confusiones.items()
                    if n >= 2 and (a := k.split(">"))[0] == c and (b := a[1])}
            buenas = [c for c in cand if _known(c, extra)]
            if len(buenas) == 1:
                out.append({"texto": w, "sugerencia": _fit(w, buenas[0]), "motivo": "confusión de carácter que ya corregiste antes"})
                vistos.add(w)
    return out


def suggest(text, extra=(), nombre=False, pares=None, confusiones=None):
    """[{texto, sugerencia, motivo}] para un texto. `extra`: palabras que la persona ya confirmó.
    `nombre`: razón social o dirección; se exige una unión exacta porque abundan siglas y nombres propios
    («SELVA S.A.C.»)."""
    if not text or _load() is None:
        return []
    extra = {_fold(w) for w in extra}
    out, tratados = _caracteres(text, extra, nombre)
    out += aprendidas(text, extra, pares, confusiones, ya={x["texto"] for x in out})
    spans = [m for m in WORD.finditer(text) if not any(a <= m.start() < b for a, b in tratados)]
    i = 0
    while i < len(spans):
        m = spans[i]
        w = m.group(0)
        nxt = spans[i + 1] if i + 1 < len(spans) else None
        if nxt and text[m.end():nxt.start()] == " ":
            a, b = w, nxt.group(0)
            ka, kb = _known(a, extra), _known(b, extra)
            if text[nxt.end():nxt.end() + 1] in ("/", ".") or text[m.start() - 1:m.start()] in ("/", "."):
                i += 1  # «S/ 100», «S.A.C.»: soles y siglas, no palabras partidas
                continue
            # al menos un pedazo desconocido; una palabra corta común («de», «la», «con»…) no se une,
            # salvo una letra suelta que completa exactamente una palabra («SERVICI O»)
            if (not ka or not kb) and len(a) + len(b) >= 5 and not (len(a) == 1 and len(b) == 1):
                done = _joined(a + b, extra, exacto=nombre or min(len(a), len(b)) == 1)
                short_known = (ka and len(a) <= 3) or (kb and len(b) <= 3)
                exact = done is not None and _fold(done) == _fold(a + b)
                if done and (not short_known or (exact and min(len(a), len(b)) == 1)):
                    out.append({"texto": text[m.start():nxt.end()], "sugerencia": _fit(a, done), "motivo": "palabra partida"})
                    i += 2
                    continue
        i += 1
    return out


def apply(text, suggestions):
    """El texto con las sugerencias aplicadas (para mostrarlo; el original no se toca)."""
    for s in suggestions:
        text = text.replace(s["texto"], s["sugerencia"], 1)
    return text
