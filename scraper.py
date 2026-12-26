import os
import re
import html
import json
import hashlib
import statistics
import unicodedata
import requests
from datetime import datetime, date, timezone

# ==============================================================================
# CONFIGURACIÓN SIMPLE (MÁLAGA CAPITAL + OESTE/NORTE + COSTA CERCANA)
# ==============================================================================
CONFIG = {
    "precio_min": 50000,
    "precio_max": 350000,
    "m2_min": 35,
    "itp_pct": 0.07,                  # 7% ITP Andalucía
    "gastos_notaria_reg_pct": 0.015,  # 1.5% notaría, registro y gestoría
    "gastos_anuales_pct_renta": 0.18,
    # Rectángulo exacto: Málaga capital, Teatinos, Valle-Inclán, Huelin, Churriana,
    # Alhaurín de la Torre, Torremolinos, Benalmádena, Fuengirola, Rincón, Campanillas, Puerto de la Torre
    # (Excluye interior lejano: Comares, Alozaina, Casabermeja, Antequera, Ronda, Marbella)
    "lat_min": 36.53,
    "lat_max": 36.78,
    "lng_min": -4.65,
    "lng_max": -4.27,
    "centro_lat": 36.685,
    "centro_lng": -4.485,
    "umbral_chollo_pct": -15.0,
    "umbral_bajada_eur": -5000,
    "dias_retencion_historial": 90,
}

# Solo los 2 actores confirmados en tus ejecuciones previas, con sus parámetros originales
PORTALES = [
    {
        "nombre": "Idealista",
        "actor": "igolaizola~idealista-scraper",
        "dominio": "https://www.idealista.com",
        "payload": {
            "country": "es",
            "operation": "sale",
            "propertyType": "homes",
            "location": "0-EU-ES-29",
            "maxItems": 100,
            "proxyConfig": {"useApifyProxy": True},
        },
    },
    {
        "nombre": "Yaencontre",
        "actor": "igolaizola~yaencontre-scraper",
        "dominio": "https://www.yaencontre.com",
        "payload": {
            "location": "Malaga",
            "operation": "sale",
            "maxItems": 60,
        },
    },
]

# Barrios/municipios del corredor: (Nombre visible, alias sin tildes, €/m² alquiler orientativo)
ZONAS = [
    ("Teatinos", ["teatinos", "el consul", "consul", "universidad", "santa ines", "el romeral"], 14.5),
    ("Valle-Inclán", ["valle-inclan", "valle inclan", "la roca", "carranque", "nueva malaga", "martiricos", "carlos haya"], 13.8),
    ("Cruz de Humilladero", ["cruz de humilladero", "cruz humilladero", "los tilos", "portada alta", "san rafael", "santa cristina"], 13.0),
    ("Huelin / Ctra. Cádiz", ["huelin", "carretera de cadiz", "carretera cadiz", "la paz", "la luz", "torcal", "delicias", "san andres", "vistafranca", "pacifico", "misericordia"], 14.0),
    ("Churriana", ["churriana", "guadalmar", "san julian", "el olivar", "cortijo de maza", "monsalvez"], 12.0),
    ("Alhaurín de la Torre", ["alhaurin de la torre", "retamar", "capellania", "pinos de alhaurin", "zapata", "taralpe", "torrealqueria"], 11.2),
    ("Torremolinos", ["torremolinos", "carihuela", "playamar", "los alamos", "pinillo", "montemar", "bajondillo", "la colina", "calvario"], 14.2),
    ("Benalmádena", ["benalmadena", "arroyo de la miel", "torrequebrada", "torremuelle", "puerto marina", "solymar", "santangelo", "montealto", "higueron"], 14.2),
    ("Puerto de la Torre", ["puerto de la torre", "atabal", "los morales", "tomillar", "fuente alegre"], 12.0),
    ("Campanillas", ["campanillas", "santa rosalia", "maqueda", "tarajal", "huertecilla", "colmenarejo"], 11.2),
    ("Fuengirola", ["fuengirola", "los boliches", "boliches", "torreblanca", "carvajal", "las lagunas"], 13.5),
    ("Rincón de la Victoria", ["rincon de la victoria", "cala del moral", "torre de benagalbon", "benagalbon"], 12.0),
]

ALQ_REF = {nombre: alq for nombre, _, alq in ZONAS}
ALQ_REF["Málaga"] = 13.5

REGEX_BASURA = re.compile(
    r"(okupa|ocupad|sin\s+posesi[oó]n|ilegal|nuda\s+propiedad|usufructo|"
    r"subasta|cesi[oó]n\s+de\s+remate|finca\s+r[uú]stica|cortijo|parcela|"
    r"terreno|local\s+comercial|casa\s+cueva)",
    re.IGNORECASE,
)
REGEX_ANEXO = re.compile(r"\b(garaje|trastero)\b", re.IGNORECASE)
REGEX_VIVIENDA = re.compile(
    r"\b(piso|vivienda|apartamento|[aá]tico|d[uú]plex|estudio|casa|chalet|adosado|pareado|bajo)\b",
    re.IGNORECASE,
)

APIFY_TOKEN = os.environ.get("APIFY_TOKEN")
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")


def sin_tildes(texto: str) -> str:
    s = unicodedata.normalize("NFD", str(texto or "").lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def parse_num(val):
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"\d[\d.,]*", str(val))
    if not m:
        return None
    num = m.group(0)
    if "." in num and "," in num:
        num = num.replace(".", "").replace(",", ".")
    elif "." in num and len(num.split(".")[-1]) == 3:
        num = num.replace(".", "")
    elif "," in num:
        num = num.replace(",", "") if len(num.split(",")[-1]) == 3 else num.replace(",", ".")
    try:
        return float(num)
    except ValueError:
        return None


def detectar_zona(texto: str) -> str:
    t = sin_tildes(texto)
    for nombre, alias_lista, _ in ZONAS:
        for alias in alias_lista:
            if alias in t:
                return nombre
    return "Málaga"


def es_basura(titulo: str, descripcion: str, url: str) -> bool:
    todo = f"{titulo} {descripcion} {url}"
    if REGEX_BASURA.search(todo):
        return True
    if REGEX_ANEXO.search(f"{titulo} {url}") and not REGEX_VIVIENDA.search(f"{titulo} {url}"):
        return True
    return False


def normalizar_estado(raw) -> str:
    s = sin_tildes(raw)
    if any(k in s for k in ("reform", "rehab", "renew", "renovat")):
        return "A reformar"
    if any(k in s for k in ("new", "nueva", "estrenar", "obra")):
        return "Obra nueva"
    return "Buen estado"


def extraer_coords(item: dict):
    loc = item.get("location") if isinstance(item.get("location"), dict) else {}
    coords = item.get("coordinates") if isinstance(item.get("coordinates"), dict) else {}
    lat = item.get("latitude") or item.get("lat") or loc.get("latitude") or loc.get("lat") or coords.get("latitude") or coords.get("lat")
    lng = item.get("longitude") or item.get("lng") or item.get("lon") or loc.get("longitude") or loc.get("lng") or coords.get("longitude") or coords.get("lng")
    try:
        return float(lat), float(lng)
    except (TypeError, ValueError):
        return None, None


def extraer_imagen(item: dict) -> str:
    for k in ("thumbnail", "mainImage", "image", "coverImage"):
        v = item.get(k)
        if isinstance(v, str) and v.startswith("http"):
            return v
    for k in ("images", "photos", "multimedia"):
        arr = item.get(k)
        if isinstance(arr, list) and arr:
            first = arr[0]
            if isinstance(first, str) and first.startswith("http"):
                return first
            if isinstance(first, dict):
                for sub in ("url", "src", "href"):
                    v = first.get(sub)
                    if isinstance(v, str) and v.startswith("http"):
                        return v
    return ""


def llamar_apify(actor_id: str, payload: dict):
    if not APIFY_TOKEN:
        return [], "Falta APIFY_TOKEN"
    url = f"https://api.apify.com/v2/acts/{actor_id}/run-sync-get-dataset-items?token={APIFY_TOKEN}&timeout=240"
    try:
        r = requests.post(url, json=payload, timeout=260)
        if r.status_code in (402, 429):
            return [], f"Límite API ({r.status_code})"
        if not r.ok:
            return [], f"HTTP {r.status_code}: {r.text[:160]}"
        data = r.json()
        return (data if isinstance(data, list) else []), "OK"
    except requests.Timeout:
        return [], "Timeout"
    except Exception as e:
        return [], str(e)[:160]


def mapear_item(item: dict, portal: str, dominio: str):
    price_info = item.get("priceInfo") if isinstance(item.get("priceInfo"), dict) else {}
    price_nested = price_info.get("price") if isinstance(price_info.get("price"), dict) else {}
    precio = parse_num(item.get("price") or price_nested.get("amount") or item.get("priceAmount") or item.get("precio"))
    m2 = parse_num(item.get("size") or item.get("surface") or item.get("squareMeters") or item.get("area") or item.get("builtArea"))

    if precio is None or m2 is None:
        return None
    if not (CONFIG["precio_min"] <= precio <= CONFIG["precio_max"]) or m2 < CONFIG["m2_min"]:
        return None

    url = str(item.get("url") or item.get("detailUrl") or item.get("link") or "").strip()
    if url and not url.startswith("http"):
        url = dominio + ("" if url.startswith("/") else "/") + url

    suggested = item.get("suggestedTexts") if isinstance(item.get("suggestedTexts"), dict) else {}
    partes = [item.get("neighborhood"), item.get("district"), item.get("municipality"), item.get("city"), item.get("address")]
    ubicacion = ", ".join(dict.fromkeys(str(p).strip() for p in partes if p and not isinstance(p, dict)))
    titulo = str(suggested.get("title") or item.get("title") or item.get("name") or f"Vivienda en {ubicacion or 'Málaga'}").strip()
    descripcion = str(item.get("description") or item.get("comment") or "").strip()

    if es_basura(titulo, descripcion, url):
        return None

    lat, lng = extraer_coords(item)
    gps_exacto = False
    if lat is not None and lng is not None:
        if not (CONFIG["lat_min"] <= lat <= CONFIG["lat_max"] and CONFIG["lng_min"] <= lng <= CONFIG["lng_max"]):
            return None
        gps_exacto = True
    else:
        texto_check = sin_tildes(f"{ubicacion} {titulo} {url}")
        permitidas = ["malaga"] + [a for _, aliases, _ in ZONAS for a in aliases]
        if not any(p in texto_check for p in permitidas):
            return None
        lat = CONFIG["centro_lat"]
        lng = CONFIG["centro_lng"]

    zona = detectar_zona(f"{ubicacion} {titulo} {url}")
    precio_r = round(precio)
    m2_r = round(m2)
    precio_m2 = round(precio_r / m2_r)
    habitaciones = int(parse_num(item.get("rooms") or item.get("bedrooms") or item.get("habitaciones")) or 0)
    estado = normalizar_estado(item.get("status") or item.get("conservation") or item.get("condition"))
    imagen = extraer_imagen(item)

    m2_eq = m2_r if m2_r <= 80 else 80 + (m2_r - 80) * 0.4
    alq_est = round(m2_eq * ALQ_REF.get(zona, 13.5))

    raw_code = item.get("propertyCode") or item.get("id")
    if raw_code:
        uid = f"{portal.lower()}_{raw_code}"
    else:
        digest = hashlib.md5((url or f"{zona}_{precio_r}_{m2_r}").encode("utf-8")).hexdigest()[:12]
        uid = f"{portal.lower()}_{digest}"

    calidad = (3 if imagen else 0) + (2 if gps_exacto else 0) + (1 if ubicacion else 0)

    return {
        "id": uid,
        "portal": portal,
        "titulo": titulo,
        "ubicacion": ubicacion or zona,
        "zona": zona,
        "precio": precio_r,
        "m2": m2_r,
        "precio_m2": precio_m2,
        "habitaciones": habitaciones,
        "estado": estado,
        "lat": round(lat, 5),
        "lng": round(lng, 5),
        "url": url,
        "imagen": imagen,
        "alquiler_orientativo": alq_est,
        "itp_pct": round(CONFIG["itp_pct"] * 100, 1),
        "gastos_mensuales_est": round((alq_est * 12 * CONFIG["gastos_anuales_pct_renta"]) / 12),
        "_calidad": calidad,
    }


def deduplicar(lista: list) -> list:
    por_url = {}
    for p in lista:
        k = p["url"] or p["id"]
        if k not in por_url or p["_calidad"] > por_url[k]["_calidad"]:
            por_url[k] = p

    candidatos = sorted(por_url.values(), key=lambda x: x["_calidad"], reverse=True)
    unicos = []
    for c in candidatos:
        dup = False
        for ex in unicos:
            if c["zona"] == ex["zona"] and abs(c["m2"] - ex["m2"]) <= 2:
                if abs(c["precio"] - ex["precio"]) / max(c["precio"], ex["precio"]) <= 0.03:
                    dup = True
                    break
        if not dup:
            unicos.append(c)

    for p in unicos:
        p.pop("_calidad", None)
    return unicos


def cargar_historial() -> dict:
    if not os.path.exists("historial.json"):
        return {}
    try:
        with open("historial.json", "r", encoding="utf-8") as f:
            d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def enviar_telegram(alertas: list):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID or not alertas:
        return
    lineas = [f"<b>Radar Málaga · {len(alertas)} alerta(s)</b>"]
    for p, motivo in alertas[:12]:
        precio_fmt = f"{p['precio']:,}".replace(",", ".")
        tit = html.escape(p["titulo"][:80])
        lineas.append(
            f"• <b>{html.escape(p['zona'])}</b> ({p['portal']}) — {html.escape(motivo)}\n"
            f"  {tit}\n"
            f"  {precio_fmt} € · {p['m2']} m² ({p['precio_m2']} €/m² vs {p['mediana_zona_m2']})\n"
            f"  {p['dias_en_radar']} días en radar · <a href='{html.escape(p['url'])}'>Ver anuncio</a>"
        )
    try:
        requests.post(
            f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": "\n\n".join(lineas)[:3900],
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
    except Exception as e:
        print(f"[AVISO] Telegram: {e}")


def main():
    ahora = datetime.now(timezone.utc)
    hoy_str = ahora.strftime("%Y-%m-%d")
    hoy_dt = ahora.date()

    resumen = {}
    brutos = []

    for cfg in PORTALES:
        nombre = cfg["nombre"]
        print(f"Consultando {nombre}...")
        raw, estado = llamar_apify(cfg["actor"], cfg["payload"])
        validos = 0
        for item in raw:
            if not isinstance(item, dict):
                continue
            obj = mapear_item(item, nombre, cfg["dominio"])
            if obj:
                brutos.append(obj)
                validos += 1
        resumen[nombre] = {"recibidos": len(raw), "validos": validos, "estado": estado}
        print(f" -> {nombre}: {len(raw)} recibidos, {validos} pasan filtros ({estado}).")

    items = deduplicar(brutos)
    print(f"Total tras deduplicar: {len(items)} inmuebles.")

    if not items:
        print("[PROTECCIÓN] 0 inmuebles válidos hoy. NO se sobrescribe data.json.")
        return

    mediana_global = round(statistics.median([p["precio_m2"] for p in items]))
    por_zona = {}
    for p in items:
        por_zona.setdefault(p["zona"], []).append(p["precio_m2"])
    medianas = {
        z: round(statistics.median(v)) if len(v) >= 3 else mediana_global
        for z, v in por_zona.items()
    }

    historial_raw = cargar_historial()
    historial = {}
    for k, v in historial_raw.items():
        if isinstance(v, dict):
            f_ult = v.get("fecha_ultima") or v.get("fecha") or hoy_str
            try:
                if (hoy_dt - date.fromisoformat(f_ult)).days <= CONFIG["dias_retencion_historial"]:
                    historial[k] = v
            except Exception:
                historial[k] = v

    alertas = []
    for p in items:
        med = medianas[p["zona"]]
        diff_pct = round(((p["precio_m2"] - med) / med) * 100, 1)
        p["mediana_zona_m2"] = med
        p["diff_vs_zona_pct"] = diff_pct

        prev = historial.get(p["id"])
        cambio_precio = 0
        precio_anterior = None
        fecha_cambio = None

        if prev is None:
            primera_vez = hoy_str
            dias_en_radar = 0
            es_nuevo = True
        else:
            primera_vez = prev.get("primera_vez") or prev.get("fecha") or hoy_str
            try:
                dias_en_radar = max(0, (hoy_dt - date.fromisoformat(primera_vez)).days)
            except Exception:
                dias_en_radar = 0
            es_nuevo = (primera_vez == hoy_str)
            p_prev = prev.get("precio")
            if p_prev is not None and p["precio"] != p_prev:
                cambio_precio = p["precio"] - p_prev
                precio_anterior = p_prev
                fecha_cambio = hoy_str
            elif prev.get("fecha_cambio") == hoy_str and prev.get("precio_anterior"):
                cambio_precio = p["precio"] - prev["precio_anterior"]
                precio_anterior = prev["precio_anterior"]
                fecha_cambio = hoy_str

        p["es_nuevo"] = es_nuevo
        p["cambio_precio"] = cambio_precio
        p["dias_en_radar"] = dias_en_radar

        ya_alertado = bool(prev and prev.get("ultima_alerta") == hoy_str and prev.get("precio") == p["precio"])
        motivo = None
        if cambio_precio <= CONFIG["umbral_bajada_eur"]:
            motivo = f"BAJADA {cambio_precio:,} € ({diff_pct:+.1f}% vs zona)"
        elif es_nuevo and diff_pct <= CONFIG["umbral_chollo_pct"]:
            motivo = f"NUEVO CHOLLO ({diff_pct:+.1f}% vs zona)"

        ultima_alerta = prev.get("ultima_alerta") if prev else None
        if motivo and not ya_alertado:
            alertas.append((p, motivo))
            ultima_alerta = hoy_str

        historial[p["id"]] = {
            "precio": p["precio"],
            "precio_anterior": precio_anterior,
            "primera_vez": primera_vez,
            "fecha_ultima": hoy_str,
            "fecha_cambio": fecha_cambio,
            "ultima_alerta": ultima_alerta,
        }

    items.sort(key=lambda x: (x["diff_vs_zona_pct"], x["cambio_precio"]))

    salida = {
        "version": 2,
        "ultima_actualizacion": ahora.isoformat(),
        "itp_aplicado_pct": round(CONFIG["itp_pct"] * 100, 1),
        "resumen": resumen,
        "medianas_zona_m2": medianas,
        "total_inmuebles": len(items),
        "inmuebles": items,
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(salida, f, ensure_ascii=False, indent=2)
    with open("historial.json", "w", encoding="utf-8") as f:
        json.dump(historial, f, ensure_ascii=False, indent=2)

    enviar_telegram(alertas)
    print(f"OK: {len(items)} inmuebles guardados. Alertas Telegram: {len(alertas)}.")


if __name__ == "__main__":
    main()
