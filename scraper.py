import os
import json
import random
import requests
from datetime import datetime, timezone

# ==============================================================================
# CONFIGURACIÓN MÁLAGA (5 PORTALES PRINCIPALES DE ESPAÑA)
# ==============================================================================
CONFIG = {
    "zona_nombre": "Málaga",
    "itp_pct": 0.07,                     # 7% ITP en Andalucía
    "gastos_notaria_reg_pct": 0.015,     # 1.5% notaría, registro y gestoría
    "alquiler_m2_medio": 14.5,           # €/m² mensual medio en Málaga
    "gastos_anuales_pct_renta": 0.15,    # 15% gastos anuales (IBI, comunidad, seguro)
    "max_anuncios_portal": 35,           # 35 por portal = hasta ~175 pisos/día (coste 0 €)
    # Coordenadas estrictas de la provincia de Málaga (bloquea cualquier otra zona)
    "lat_min": 36.30,
    "lat_max": 37.30,
    "lng_min": -5.65,
    "lng_max": -3.70,
    "centro_lat": 36.7213,
    "centro_lng": -4.4214,
}

APIFY_TOKEN = os.environ.get("APIFY_TOKEN")

# Actores verificados y sus parámetros exactos para Málaga
PORTALES = [
    {
        "nombre": "Idealista",
        "actor": "igolaizola~idealista-scraper",
        "dominio": "https://www.idealista.com",
        "payload": {
            "country": "es",
            "operation": "sale",
            "propertyType": "homes",
            "location": "0-EU-ES-29",  # Provincia de Málaga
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
            "maxItems": min(CONFIG["max_anuncios_portal"], 25),
        },
    },
]


def ejecutar_actor_apify(actor_id: str, payload: dict) -> list:
    if not APIFY_TOKEN:
        raise ValueError("Falta el secreto APIFY_TOKEN en GitHub.")
    url = f"https://api.apify.com/v2/acts/{actor_id}/run-sync-get-dataset-items?token={APIFY_TOKEN}&timeout=240"
    try:
        r = requests.post(url, json=payload, timeout=260)
        if not r.ok:
            print(f"[AVISO] {actor_id} respondió {r.status_code}: {r.text[:250]}")
            return []
        data = r.json()
        return data if isinstance(data, list) else []
    except Exception as e:
        print(f"[AVISO] Error en {actor_id}: {e}")
        return []


def normalizar_estado(raw) -> str:
    s = str(raw or "").lower()
    if any(k in s for k in ["reform", "renew", "rehab", "renovat"]):
        return "A reformar"
    if any(k in s for k in ["new", "nueva", "estrenar", "obra"]):
        return "Obra nueva"
    return "Buen estado"


def calcular_metricas(precio: float, m2: float) -> dict:
    gastos_compra = precio * (CONFIG["itp_pct"] + CONFIG["gastos_notaria_reg_pct"])
    inversion_total = precio + gastos_compra
    alquiler_mensual = round(m2 * CONFIG["alquiler_m2_medio"])
    alquiler_anual = alquiler_mensual * 12
    gastos_anuales = alquiler_anual * CONFIG["gastos_anuales_pct_renta"]
    roi_bruto = round((alquiler_anual / precio) * 100, 2) if precio > 0 else 0
    roi_neto = round(((alquiler_anual - gastos_anuales) / inversion_total) * 100, 2) if inversion_total > 0 else 0

    return {
        "itp_pct": round(CONFIG["itp_pct"] * 100, 1),
        "inversion_total": round(inversion_total),
        "alquiler_estimado": alquiler_mensual,
        "gastos_anuales_est": round(gastos_anuales),
        "roi_bruto": roi_bruto,
        "roi_neto": roi_neto,
    }


def esta_en_malaga(lat: float, lng: float) -> bool:
    return (
        CONFIG["lat_min"] <= lat <= CONFIG["lat_max"]
        and CONFIG["lng_min"] <= lng <= CONFIG["lng_max"]
    )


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
    for key in ("thumbnail", "mainImage", "image", "coverImage"):
        val = item.get(key)
        if isinstance(val, str) and val.startswith("http"):
            return val
    for key in ("images", "photos", "multimedia"):
        arr = item.get(key)
        if isinstance(arr, list) and arr:
            first = arr[0]
            if isinstance(first, str) and first.startswith("http"):
                return first
            if isinstance(first, dict):
                for sub in ("url", "src", "href"):
                    if isinstance(first.get(sub), str) and first[sub].startswith("http"):
                        return first[sub]
    return ""


def mapear_inmueble(item: dict, portal: str, dominio: str):
    precio = (
        item.get("price")
        or (item.get("priceInfo", {}).get("price", {}).get("amount") if isinstance(item.get("priceInfo"), dict) else None)
        or item.get("priceAmount")
        or item.get("precio")
    )
    m2 = (
        item.get("size")
        or item.get("surface")
        or item.get("squareMeters")
        or item.get("area")
        or item.get("builtArea")
        or item.get("surfaceArea")
    )
    try:
        precio, m2 = float(precio), float(m2)
    except (TypeError, ValueError):
        return None
    if precio < 20000 or m2 < 15:
        return None

    url = item.get("url") or item.get("detailUrl") or item.get("link") or item.get("href") or ""
    if url and not url.startswith("http"):
        url = dominio + ("" if url.startswith("/") else "/") + url

    ubicacion_partes = [
        item.get("neighborhood"),
        item.get("district"),
        item.get("municipality"),
        item.get("city"),
        item.get("address"),
    ]
    ubicacion = ", ".join(dict.fromkeys(str(p) for p in ubicacion_partes if p and not isinstance(p, dict))) or CONFIG["zona_nombre"]

    lat, lng = extraer_coordenadas(item)
    if lat is not None and lng is not None:
        if not esta_en_malaga(lat, lng):
            return None
    else:
        # Si el portal no incluye GPS exacto, solo se acepta si menciona Málaga o Costa del Sol
        texto_check = f"{ubicacion} {url}".lower()
        zonas_ok = ["malaga", "málaga", "benalmadena", "benalmádena", "torremolinos", "fuengirola", "marbella", "mijas", "estepona", "rincon", "velez", "nerja", "antequera", "ronda"]
        if not any(z in texto_check for z in zonas_ok):
            return None
        lat = CONFIG["centro_lat"] + random.uniform(-0.02, 0.02)
        lng = CONFIG["centro_lng"] + random.uniform(-0.02, 0.02)

    metricas = calcular_metricas(precio, m2)
    suggested = item.get("suggestedTexts") if isinstance(item.get("suggestedTexts"), dict) else {}
    titulo = suggested.get("title") or item.get("title") or item.get("name") or f"Vivienda en {ubicacion}"

    return {
        "id": f"{portal.lower().replace('.', '')}_{item.get('propertyCode') or item.get('id') or abs(hash(url))}",
        "portal": portal,
        "titulo": str(titulo),
        "ubicacion": ubicacion,
        "precio": round(precio),
        "m2": round(m2),
        "precio_m2": round(precio / m2),
        "habitaciones": int(item.get("rooms") or item.get("bedrooms") or item.get("habitaciones") or 0),
        "estado": normalizar_estado(item.get("status") or item.get("conservation") or item.get("condition")),
        "lat": lat,
        "lng": lng,
        "url": url,
        "imagen": extraer_imagen(item),
        "fecha": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        **metricas,
    }


def main():
    propiedades, urls_vistas = [], set()

    for cfg in PORTALES:
        nombre = cfg["nombre"]
        print(f"Consultando {nombre} (Málaga)...")
        raw_items = ejecutar_actor_apify(cfg["actor"], cfg["payload"])
        validos = 0
        for raw in raw_items:
            inmueble = mapear_inmueble(raw, nombre, cfg["dominio"])
            if inmueble and inmueble["url"] not in urls_vistas:
                urls_vistas.add(inmueble["url"])
                propiedades.append(inmueble)
                validos += 1
        print(f" -> {nombre}: {len(raw_items)} brutos, {validos} válidos en Málaga.")

    propiedades.sort(key=lambda x: x["roi_neto"], reverse=True)
    salida = {
        "ultima_actualizacion": datetime.now(timezone.utc).isoformat(),
        "zona": CONFIG["zona_nombre"],
        "itp_aplicado_pct": round(CONFIG["itp_pct"] * 100, 1),
        "alquiler_m2_referencia": CONFIG["alquiler_m2_medio"],
        "total_inmuebles": len(propiedades),
        "inmuebles": propiedades,
    }
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(salida, f, ensure_ascii=False, indent=2)
    print(f"TOTAL: {len(propiedades)} inmuebles reales de Málaga guardados en data.json")


if __name__ == "__main__":
    main()
