import os
import re
import json
import math
import random
import statistics
import unicodedata
import requests
from datetime import datetime, date, timezone

# ==============================================================================
# CONFIGURACIÓN DE INVERSIÓN Y CORREDOR MÁLAGA
# ==============================================================================
CONFIG = {
    "zona_nombre": "Corredor Málaga (Oeste/Norte y Costa cercana)",
    "itp_pct": 0.07,                  # 7% ITP Andalucía
    "gastos_notaria_reg_pct": 0.015,  # 1.5% notaría, registro y gestoría
    "gastos_anuales_pct_renta": 0.18, # 18% orientativo (IBI, comunidad, seguro, mantenimiento)
    # Límites estrictos para proteger cuota gratuita de Apify
    "max_anuncios_portal": 55,
    "max_anuncios_habitaclia": 40,
    # Filtros duros de inversión
    "precio_min": 60000,
    "precio_max": 260000,
    "m2_min": 40,
    "hab_min": 1,
    # Centro geográfico del corredor y radio máximo estricto
    "centro_lat": 36.685,
    "centro_lng": -4.485,
    "radio_km_max": 18.0,
    # Umbrales de señal y alerta Telegram
    "umbral_chollo_pct": -15.0,
    "umbral_bajada_eur": -5000,
    "dias_retencion_historial": 90,
}

# Exactamente las 10 zonas del corredor objetivo:
# clave normalizada -> (Nombre zona, €/m² compra ref fallback, €/m² alquiler orientativo)
ZONAS_CORREDOR = [
    ("Teatinos", ["teatinos", "el consul", "consul", "universidad", "ciudad universitaria", "finca la palma", "colonia santa ines", "santa ines", "el romeral"], 3150, 14.5),
    ("Valle-Inclán", ["valle-inclan", "valle inclan", "la roca", "suarez", "carlos haya", "carranque", "nueva malaga", "martiricos"], 2950, 13.8),
    ("Cruz de Humilladero", ["cruz de humilladero", "cruz humilladero", "los tilos", "san rafael", "portada alta", "camino san rafael", "los prados", "la union", "santa cristina", "tira de pichon", "tiro de pichon"], 2750, 13.0),
    ("Huelin / Carretera de Cádiz", ["huelin", "carretera de cadiz", "carretera cadiz", "la paz", "la luz", "el torcal", "torcal", "giron", "delicias", "san andres", "vistafranca", "dos hermanas", "parque mediterraneo", "santa paula", "pacifico", "misericordia", "tabacalera"], 3100, 14.0),
    ("Churriana", ["churriana", "guadalmar", "san julian", "el olivar", "cortijo de maza", "heliomar", "monsalvez", "las pedrizas", "finca monsalvez"], 2550, 12.0),
    ("Alhaurín de la Torre", ["alhaurin de la torre", "retamar", "capellania", "pinos de alhaurin", "zapata", "taralpe", "peralta", "el lauro", "torrealqueria", "cortijos del sol"], 2450, 11.2),
    ("Torremolinos", ["torremolinos", "la carihuela", "carihuela", "playamar", "los alamos", "el pinillo", "pinillo", "montemar", "bajondillo", "la colina", "calvario"], 3250, 14.2),
    ("Benalmádena", ["benalmadena", "arroyo de la miel", "torrequebrada", "torremuelle", "puerto marina", "solymar", "sierrezuela", "la capellania", "santangelo", "montealto", "higueron"], 3350, 14.2),
    ("Puerto de la Torre", ["puerto de la torre", "el atabal", "atabal", "los morales", "los ramos", "el tomillar", "fuente alegre", "los asperones", "tamisa"], 2550, 12.0),
    ("Campanillas", ["campanillas", "santa rosalia", "maqueda", "el tarajal", "huertecilla", "colmenarejo", "los chopos", "pta"], 2300, 11.2),
]

ZONA_META = {nombre: {"ref_compra_m2": ref_c, "ref_alq_m2": ref_a} for nombre, _, ref_c, ref_a in ZONAS_CORREDOR}

# Filtro anti-basura sobre titulo + descripcion + url
REGEX_BASURA_ESTRICTO = re.compile(
    r"(okupa|ocupad|sin\s+posesi[oó]n|ilegal|nuda\s+propiedad|usufructo|"
    r"subasta|cesi[oó]n\s+de\s+remate|finca\s+r[uú]stica|cortijo|parcela|"
    r"terreno|local\s+comercial|casa\s+cueva)",
    re.IGNORECASE,
)

# Garaje/trastero: descarta si el anuncio es un garaje/trastero (evita descartar pisos "con garaje")
REGEX_ANEXO_NO_VIVIENDA = re.compile(
    r"(?:^|\b)(garaje|trastero)(?:\b|$)",
    re.IGNORECASE,
)
REGEX_ES_VIVIENDA = re.compile(
    r"\b(piso|vivienda|apartamento|[aá]tico|d[uú]plex|estudio|casa|chalet|adosado|pareado|bajo|planta)\b",
    re.IGNORECASE,
)
REGEX_HABITACIONES = re.compile(r"\b(\d{1,2})\s*(?:hab(?:itaci[oó]n(?:es)?)?|dorm(?:itorio)?s?)\b", re.IGNORECASE)

APIFY_TOKEN = os.environ.get("APIFY_TOKEN")
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

# 5 actores de Apify configurados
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
            "minPrice": CONFIG["precio_min"],
            "maxPrice": CONFIG["precio_max"],
            "minSize": CONFIG["m2_min"],
            "maxItems": CONFIG["max_anuncios_portal"],
            "proxyConfig": {"useApifyProxy": True},
        },
    },
    {
        "nombre": "Fotocasa",
        "actor": "igolaizola~fotocasa-scraper",
        "dominio": "https://www.fotocasa.es",
        "payload": {
            "location": "Malaga",
            "operation": "buy",
            "propertyType": "home",
            "maxItems": CONFIG["max_anuncios_portal"],
        },
    },
    {
        "nombre": "Pisos.com",
        "actor": "logiover~pisos-com-property-scraper",
        "dominio": "https://www.pisos.com",
        "payload": {
            "transactionType": "sale",
            "propertyType": "apartment",
            "location": "malaga",
            "maxListings": CONFIG["max_anuncios_portal"],
            "maxPages": 3,
            "proxyConfiguration": {"useApifyProxy": True},
        },
    },
    {
        "nombre": "Yaencontre",
        "actor": "igolaizola~yaencontre-scraper",
        "dominio": "https://www.yaencontre.com",
        "payload": {
            "location": "Malaga",
            "operation": "sale",
            "maxItems": CONFIG["max_anuncios_portal"],
        },
    },
    {
        "nombre": "Habitaclia",
        "actor": "getascraper~habitaclia-scraper",
        "dominio": "https://www.habitaclia.com",
        "payload": {
            "operation": "buy",
            "propertyType": "homes",
            "locations": ["malaga-provincia"],
            "maxItems": CONFIG["max_anuncios_habitaclia"],
        },
    },
]


def normalizar_texto(texto: str) -> str:
    s = unicodedata.normalize("NFD", str(texto or "").lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def parse_numero(valor):
    if valor is None or isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        return float(valor)
    s = str(valor).strip()
    if not s:
        return None
    match = re.search(r"\d[\d.,]*", s)
    if not match:
        return None
    num = match.group(0)
    if "." in num and "," in num:
        num = num.replace(".", "").replace(",", ".")
    elif "." in num:
        partes = num.split(".")
        if len(partes[-1]) == 3:
            num = "".join(partes)
    elif "," in num:
        partes = num.split(",")
        if len(partes[-1]) == 3:
            num = "".join(partes)
        else:
            num = num.replace(",", ".")
    try:
        return float(num)
    except ValueError:
        return None


def distancia_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def ejecutar_actor_apify(actor_id: str, payload: dict) -> list:
    if not APIFY_TOKEN:
        print("[ERROR] Falta el secreto APIFY_TOKEN.")
        return []
    url = f"https://api.apify.com/v2/acts/{actor_id}/run-sync-get-dataset-items?token={APIFY_TOKEN}&timeout=240"
    try:
        resp = requests.post(url, json=payload, timeout=260)
        if resp.status_code in (402, 429):
            print(f"[LIMITE API] {actor_id} devolvió {resp.status_code}. Se continúa con el resto.")
            return []
        if not resp.ok:
            print(f"[AVISO] {actor_id} respondió {resp.status_code}: {resp.text[:220]}")
            return []
        data = resp.json()
        return data if isinstance(data, list) else []
    except requests.Timeout:
        print(f"[TIMEOUT] {actor_id} superó el tiempo de espera. Se continúa con el resto.")
        return []
    except Exception as e:
        print(f"[AVISO] Error consultando {actor_id}: {e}")
        return []


def detectar_zona_corredor(texto: str):
    norm = normalizar_texto(texto)
    for nombre_zona, alias_lista, _, _ in ZONAS_CORREDOR:
        for alias in alias_lista:
            if re.search(rf"(?:^|[^a-z0-9]){re.escape(alias)}(?:$|[^a-z0-9])", norm):
                return nombre_zona
    return None


def es_anuncio_basura(titulo: str, descripcion: str, url: str) -> bool:
    texto_completo = f"{titulo} {descripcion} {url}"
    if REGEX_BASURA_ESTRICTO.search(texto_completo):
        return True
    titulo_url = f"{titulo} {url}"
    if REGEX_ANEXO_NO_VIVIENDA.search(titulo_url) and not REGEX_ES_VIVIENDA.search(titulo_url):
        return True
    if REGEX_ANEXO_NO_VIVIENDA.search(descripcion) and not REGEX_ES_VIVIENDA.search(texto_completo):
        return True
    return False


def normalizar_estado(raw) -> str:
    s = normalizar_texto(raw)
    if any(k in s for k in ("reform", "renew", "rehab", "renovat")):
        return "A reformar"
    if any(k in s for k in ("new", "nueva", "estrenar", "obra")):
        return "Obra nueva"
    return "Buen estado"


def extraer_coordenadas(item: dict):
    loc = item.get("location") if isinstance(item.get("location"), dict) else {}
    coords = item.get("coordinates") if isinstance(item.get("coordinates"), dict) else {}
    geo = item.get("geo") if isinstance(item.get("geo"), dict) else {}

    lat = (
        item.get("latitude") or item.get("lat")
        or loc.get("latitude") or loc.get("lat")
        or coords.get("latitude") or coords.get("lat")
        or geo.get("latitude") or geo.get("lat")
    )
    lng = (
        item.get("longitude") or item.get("lng") or item.get("lon")
        or loc.get("longitude") or loc.get("lng") or loc.get("lon")
        or coords.get("longitude") or coords.get("lng") or coords.get("lon")
        or geo.get("longitude") or geo.get("lng") or geo.get("lon")
    )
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
                    if isinstance(first.get(sub), str) and first[sub].startswith("http"):
                        return first[sub]
    return ""


def extraer_habitaciones(item: dict, texto_fallback: str) -> int:
    for key in ("rooms", "bedrooms", "habitaciones", "roomNumber", "numRooms"):
        val = parse_numero(item.get(key))
        if val is not None and val >= 0:
            return int(val)
    m = REGEX_HABITACIONES.search(texto_fallback)
    return int(m.group(1)) if m else 0


def mapear_item(item: dict, portal: str, dominio: str):
    price_info = item.get("priceInfo") if isinstance(item.get("priceInfo"), dict) else {}
    price_nested = price_info.get("price") if isinstance(price_info.get("price"), dict) else {}

    precio = parse_numero(
        item.get("price")
        or price_nested.get("amount")
        or item.get("priceAmount")
        or item.get("precio")
    )
    m2 = parse_numero(
        item.get("size")
        or item.get("surface")
        or item.get("squareMeters")
        or item.get("area")
        or item.get("builtArea")
        or item.get("surfaceArea")
    )

    if precio is None or m2 is None:
        return None
    if not (CONFIG["precio_min"] <= precio <= CONFIG["precio_max"]):
        return None
    if m2 < CONFIG["m2_min"]:
        return None

    url = str(item.get("url") or item.get("detailUrl") or item.get("link") or item.get("href") or "").strip()
    if url and not url.startswith("http"):
        url = dominio + ("" if url.startswith("/") else "/") + url

    suggested = item.get("suggestedTexts") if isinstance(item.get("suggestedTexts"), dict) else {}
    partes_ubicacion = [
        item.get("neighborhood"),
        item.get("district"),
        item.get("municipality"),
        item.get("city"),
        item.get("address"),
    ]
    ubicacion = ", ".join(dict.fromkeys(str(p).strip() for p in partes_ubicacion if p and not isinstance(p, dict)))
    titulo = str(suggested.get("title") or item.get("title") or item.get("name") or f"Vivienda en {ubicacion or 'Málaga'}").strip()
    descripcion = str(item.get("description") or item.get("comment") or item.get("summary") or "").strip()

    # Filtro anti-basura obligatorio
    if es_anuncio_basura(titulo, descripcion, url):
        return None

    # Habitaciones mínimas
    habitaciones = extraer_habitaciones(item, f"{titulo} {descripcion}")
    if habitaciones < CONFIG["hab_min"]:
        return None

    # Zona estricta dentro del corredor
    zona = detectar_zona_corredor(f"{ubicacion} {titulo} {url}")
    if not zona:
        return None

    # Filtro geográfico estricto por radio desde el centro del corredor
    lat, lng = extraer_coordenadas(item)
    gps_exacto = False
    if lat is not None and lng is not None:
        if distancia_km(lat, lng, CONFIG["centro_lat"], CONFIG["centro_lng"]) > CONFIG["radio_km_max"]:
            return None
        gps_exacto = True
    else:
        lat = round(CONFIG["centro_lat"] + random.uniform(-0.035, 0.035), 5)
        lng = round(CONFIG["centro_lng"] + random.uniform(-0.045, 0.045), 5)

    precio_round = round(precio)
    m2_round = round(m2)
    precio_m2 = round(precio_round / m2_round)
    estado = normalizar_estado(item.get("status") or item.get("conservation") or item.get("condition"))
    imagen = extraer_imagen(item)

    # Alquiler solo como referencia secundaria orientativa
    alq_m2 = ZONA_META[zona]["ref_alq_m2"]
    m2_eq = m2_round if m2_round <= 80 else 80 + (m2_round - 80) * 0.4
    alquiler_orientativo = round(m2_eq * alq_m2)

    raw_id = item.get("propertyCode") or item.get("id") or abs(hash(url or f"{zona}_{precio_round}_{m2_round}"))
    uid = f"{portal.lower().replace('.', '')}_{raw_id}"

    calidad_datos = (3 if imagen else 0) + (2 if gps_exacto else 0) + (1 if len(descripcion) > 30 else 0) + (1 if ubicacion else 0)

    return {
        "id": uid,
        "portal": portal,
        "titulo": titulo,
        "ubicacion": ubicacion or zona,
        "zona": zona,
        "precio": precio_round,
        "m2": m2_round,
        "precio_m2": precio_m2,
        "habitaciones": habitaciones,
        "estado": estado,
        "lat": lat,
        "lng": lng,
        "url": url,
        "imagen": imagen,
        "alquiler_orientativo": alquiler_orientativo,
        "itp_pct": round(CONFIG["itp_pct"] * 100, 1),
        "gastos_mensuales_est": round((alquiler_orientativo * 12 * CONFIG["gastos_anuales_pct_renta"]) / 12),
        "_calidad": calidad_datos,
    }


def deduplicar_entre_portales(inmuebles: list) -> list:
    # Primero deduplicación exacta por URL
    por_url = {}
    for p in inmuebles:
        clave_url = p["url"] or p["id"]
        if clave_url not in por_url or p["_calidad"] > por_url[clave_url]["_calidad"]:
            por_url[clave_url] = p

    candidatos = sorted(por_url.values(), key=lambda x: x["_calidad"], reverse=True)
    unicos = []

    for cand in candidatos:
        es_duplicado = False
        for existente in unicos:
            if cand["zona"] != existente["zona"]:
                continue
            if abs(cand["m2"] - existente["m2"]) <= 2:
                diff_precio = abs(cand["precio"] - existente["precio"]) / max(cand["precio"], existente["precio"])
                if diff_precio <= 0.03:
                    es_duplicado = True
                    break
        if not es_duplicado:
            unicos.append(cand)

    for p in unicos:
        p.pop("_calidad", None)
    return unicos


def cargar_historial() -> dict:
    if not os.path.exists("historial.json"):
        return {}
    try:
        with open("historial.json", "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def limpiar_historial_antiguo(historial: dict, hoy_dt: date) -> dict:
    limpio = {}
    for uid, reg in historial.items():
        if not isinstance(reg, dict):
            continue
        f_ult = reg.get("fecha_ultima") or reg.get("fecha")
        try:
            dias = (hoy_dt - date.fromisoformat(f_ult)).days
            if dias <= CONFIG["dias_retencion_historial"]:
                limpio[uid] = reg
        except Exception:
            limpio[uid] = reg
    return limpio


def enviar_telegram(lineas: list):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID or not lineas:
        return
    bloques, actual = [], ""
    for linea in lineas:
        if len(actual) + len(linea) + 2 > 3600:
            bloques.append(actual)
            actual = linea
        else:
            actual = f"{actual}\n\n{linea}" if actual else linea
    if actual:
        bloques.append(actual)

    endpoint = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    for texto in bloques:
        try:
            r = requests.post(
                endpoint,
                json={
                    "chat_id": TELEGRAM_CHAT_ID,
                    "text": texto,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=15,
            )
            if not r.ok:
                print(f"[AVISO] Telegram respondió {r.status_code}: {r.text[:200]}")
        except Exception as e:
            print(f"[AVISO] Error enviando a Telegram: {e}")


def main():
    ahora = datetime.now(timezone.utc)
    hoy_str = ahora.strftime("%Y-%m-%d")
    hoy_dt = ahora.date()

    brutos_validos = []
    for cfg in PORTALES:
        nombre = cfg["nombre"]
        print(f"Consultando {nombre}...")
        raw_items = ejecutar_actor_apify(cfg["actor"], cfg["payload"])
        validos_portal = 0
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            obj = mapear_item(raw, nombre, cfg["dominio"])
            if obj:
                brutos_validos.append(obj)
                validos_portal += 1
        print(f" -> {nombre}: {len(raw_items)} recibidos, {validos_portal} pasan filtros.")

    items = deduplicar_entre_portales(brutos_validos)
    print(f"Total tras deduplicar entre portales: {len(items)} inmuebles.")

    # Protección estricta: si hay 0 inmuebles válidos, NO sobrescribir data.json ni historial.json
    if not items:
        print("[PROTECCIÓN] 0 inmuebles válidos hoy. Se conserva el data.json anterior intacto.")
        return

    # Calcular mediana real de €/m² por zona con los inmuebles filtrados
    precios_m2_por_zona = {}
    for p in items:
        precios_m2_por_zona.setdefault(p["zona"], []).append(p["precio_m2"])

    medianas_zona = {}
    for zona, valores in precios_m2_por_zona.items():
        if len(valores) >= 3:
            medianas_zona[zona] = round(statistics.median(valores))
        else:
            medianas_zona[zona] = ZONA_META[zona]["ref_compra_m2"]

    historial = limpiar_historial_antiguo(cargar_historial(), hoy_dt)
    alertas_telegram = []

    for p in items:
        mediana = medianas_zona[p["zona"]]
        diff_pct = round(((p["precio_m2"] - mediana) / mediana) * 100, 1)
        p["mediana_zona_m2"] = mediana
        p["muestra_zona"] = len(precios_m2_por_zona[p["zona"]])
        p["diff_vs_zona_pct"] = diff_pct

        prev = historial.get(p["id"])
        cambio_precio = 0
        precio_anterior = None
        fecha_cambio = None

        if prev is None:
            es_nuevo = True
            primera_vez = hoy_str
            dias_en_radar = 0
        else:
            primera_vez = prev.get("primera_vez") or prev.get("fecha") or hoy_str
            try:
                dias_en_radar = max(0, (hoy_dt - date.fromisoformat(primera_vez)).days)
            except Exception:
                dias_en_radar = 0
            es_nuevo = (primera_vez == hoy_str)
            precio_prev = prev.get("precio")

            if precio_prev is not None and p["precio"] != precio_prev:
                cambio_precio = p["precio"] - precio_prev
                precio_anterior = precio_prev
                fecha_cambio = hoy_str
            elif prev.get("fecha_cambio") == hoy_str and prev.get("precio_anterior"):
                cambio_precio = p["precio"] - prev["precio_anterior"]
                precio_anterior = prev["precio_anterior"]
                fecha_cambio = hoy_str
            else:
                precio_anterior = prev.get("precio_anterior")
                fecha_cambio = prev.get("fecha_cambio")

        p["es_nuevo"] = es_nuevo
        p["cambio_precio"] = cambio_precio
        p["primera_vez"] = primera_vez
        p["dias_en_radar"] = dias_en_radar

        if cambio_precio <= CONFIG["umbral_bajada_eur"]:
            p["senal"] = "BAJADA"
        elif diff_pct <= CONFIG["umbral_chollo_pct"]:
            p["senal"] = "CHOLLO"
        elif es_nuevo:
            p["senal"] = "NUEVO"
        else:
            p["senal"] = ""

        # Criterio estricto de alerta Telegram (evita duplicar alerta el mismo día si no cambió el precio)
        ya_alertado_hoy = bool(
            prev and prev.get("ultima_alerta") == hoy_str and prev.get("precio") == p["precio"]
        )
        motivo = None
        if cambio_precio <= CONFIG["umbral_bajada_eur"]:
            motivo = f"BAJADA {cambio_precio:,} € ({diff_pct:+.1f}% vs zona)"
        elif es_nuevo and diff_pct <= CONFIG["umbral_chollo_pct"]:
            motivo = f"NUEVO CHOLLO ({diff_pct:+.1f}% vs zona)"

        ultima_alerta = prev.get("ultima_alerta") if prev else None
        if motivo and not ya_alertado_hoy:
            alertas_telegram.append((p, motivo))
            ultima_alerta = hoy_str

        historial[p["id"]] = {
            "precio": p["precio"],
            "precio_anterior": precio_anterior,
            "primera_vez": primera_vez,
            "fecha_ultima": hoy_str,
            "fecha_cambio": fecha_cambio,
            "ultima_alerta": ultima_alerta,
        }

    # Ordenar por mayor descuento real vs mediana de su zona
    items.sort(key=lambda x: (x["diff_vs_zona_pct"], x["cambio_precio"]))

    salida = {
        "ultima_actualizacion": ahora.isoformat(),
        "zona": CONFIG["zona_nombre"],
        "itp_aplicado_pct": round(CONFIG["itp_pct"] * 100, 1),
        "rango_precio": [CONFIG["precio_min"], CONFIG["precio_max"]],
        "medianas_zona_m2": medianas_zona,
        "total_inmuebles": len(items),
        "inmuebles": items,
    }

    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(salida, f, ensure_ascii=False, indent=2)
    with open("historial.json", "w", encoding="utf-8") as f:
        json.dump(historial, f, ensure_ascii=False, indent=2)

    if alertas_telegram:
        lineas = [f"<b>Radar Málaga · {len(alertas_telegram)} oportunidad(es) hoy</b>"]
        for p, motivo in alertas_telegram[:15]:
            precio_fmt = f"{p['precio']:,}".replace(",", ".")
            lineas.append(
                f"• <b>{p['zona']}</b> ({p['portal']}) — <b>{motivo}</b>\n"
                f"  {precio_fmt} € · {p['m2']} m² ({p['precio_m2']} €/m² vs {p['mediana_zona_m2']} €/m²)\n"
                f"  {p['habitaciones']} hab · {p['dias_en_radar']} días en radar · <a href='{p['url']}'>Abrir anuncio</a>"
            )
        enviar_telegram(lineas)

    print(f"OK: {len(items)} inmuebles guardados en data.json | {len(alertas_telegram)} alertas Telegram.")


if __name__ == "__main__":
    main()
