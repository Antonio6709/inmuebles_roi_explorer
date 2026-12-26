import os
import json
import requests
from datetime import datetime, timezone

# ==============================================================================
# CONFIGURACIÓN MÁLAGA
# ==============================================================================
CONFIG = {
    "zona_nombre": "Málaga",
    "idealista_location": "0-EU-ES-29",  # 0-EU-ES-29 = Málaga provincia (capital, Benalmádena, etc.)
    "itp_pct": 0.07,                     # 7% ITP en Andalucía
    "gastos_notaria_reg_pct": 0.015,     # 1.5% notaría, registro y gestoría
    "alquiler_m2_medio": 14.5,           # €/m² mensual medio en Málaga
    "gastos_anuales_pct_renta": 0.15,    # 15% gastos anuales (IBI, comunidad, seguro)
    "max_anuncios_portal": 60,
    # Límites geográficos estrictos de la provincia de Málaga (bloquea cualquier otra provincia)
    "lat_min": 36.30,
    "lat_max": 37.30,
    "lng_min": -5.65,
    "lng_max": -3.70,
    "urls": {
        "Fotocasa": "https://www.fotocasa.es/es/comprar/viviendas/malaga-capital/todas-las-zonas/l",
        "Habitaclia": "https://www.habitaclia.com/viviendas-malaga.htm"
    }
}

APIFY_TOKEN = os.environ.get("APIFY_TOKEN")

APIFY_ACTORS = {
    "Idealista": "igolaizola~idealista-scraper",
    "Fotocasa": "memo23~fotocasa-scraper",
    "Habitaclia": "memo23~habitaclia-scraper"
}


def ejecutar_actor_apify(actor_id: str, payload: dict) -> list:
    if not APIFY_TOKEN:
        raise ValueError("Falta el secreto APIFY_TOKEN en GitHub.")
    url = f"https://api.apify.com/v2/acts/{actor_id}/run-sync-get-dataset-items?token={APIFY_TOKEN}&timeout=240"
    try:
        r = requests.post(url, json=payload, timeout=260)
        if not r.ok:
            print(f"[AVISO] {actor_id} respondió {r.status_code}: {r.text[:300]}")
            return []
        data = r.json()
        return data if isinstance(data, list) else []
    except Exception as e:
        print(f"[AVISO] Error en {actor_id}: {e}")
        return []


def normalizar_estado(raw) -> str:
    s = str(raw or "").lower()
    if any(k in s for k in ["reform", "renew", "rehab"]):
        return "A reformar"
    if any(k in s for k in ["new", "nueva", "estrenar"]):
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


def mapear_inmueble(item: dict, portal: str):
    precio = item.get("price") or item.get("priceInfo", {}).get("price", {}).get("amount")
    m2 = item.get("size") or item.get("surface") or item.get("squareMeters")
    try:
        precio, m2 = float(precio), float(m2)
    except (TypeError, ValueError):
        return None
    if precio < 20000 or m2 < 15:
        return None

    lat = item.get("latitude") or item.get("lat") or item.get("coordinates", {}).get("latitude")
    lng = item.get("longitude") or item.get("lng") or item.get("coordinates", {}).get("longitude")
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return None

    # Bloqueo estricto: si no cae dentro de Málaga, se descarta
    if not esta_en_malaga(lat, lng):
        return None

    url = item.get("url") or item.get("detailUrl") or item.get("link") or ""
    if url and not url.startswith("http"):
        dominios = {
            "Idealista": "https://www.idealista.com",
            "Fotocasa": "https://www.fotocasa.es",
            "Habitaclia": "https://www.habitaclia.com"
        }
        url = dominios[portal] + url

    imgs = item.get("images")
    imagen = item.get("thumbnail") or (imgs[0] if isinstance(imgs, list) and imgs else "") or item.get("image") or ""
    metricas = calcular_metricas(precio, m2)

    ubicacion_partes = [
        item.get("neighborhood"),
        item.get("district"),
        item.get("municipality"),
        item.get("address")
    ]
    ubicacion = ", ".join(dict.fromkeys(str(p) for p in ubicacion_partes if p)) or CONFIG["zona_nombre"]

    return {
        "id": f"{portal.lower()}_{item.get('propertyCode') or item.get('id') or abs(hash(url))}",
        "portal": portal,
        "titulo": item.get("suggestedTexts", {}).get("title") or item.get("title") or f"Vivienda en {CONFIG['zona_nombre']}",
        "ubicacion": ubicacion,
        "precio": round(precio),
        "m2": round(m2),
        "precio_m2": round(precio / m2),
        "habitaciones": int(item.get("rooms") or item.get("bedrooms") or 0),
        "estado": normalizar_estado(item.get("status") or item.get("conservation")),
        "lat": lat,
        "lng": lng,
        "url": url,
        "imagen": imagen,
        "fecha": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        **metricas
    }


def main():
    propiedades, urls_vistas = [], set()

    # 1. Idealista (usa código oficial de provincia, no startUrls)
    print("Consultando Idealista (Málaga)...")
    payload_idealista = {
        "country": "es",
        "operation": "sale",
        "propertyType": "homes",
        "location": CONFIG["idealista_location"],
        "maxItems": CONFIG["max_anuncios_portal"],
        "proxyConfig": {"useApifyProxy": True}
    }
    raw_idealista = ejecutar_actor_apify(APIFY_ACTORS["Idealista"], payload_idealista)
    print(f" -> {len(raw_idealista)} registros brutos de Idealista.")
    for raw in raw_idealista:
        inmueble = mapear_inmueble(raw, "Idealista")
        if inmueble and inmueble["url"] not in urls_vistas:
            urls_vistas.add(inmueble["url"])
            propiedades.append(inmueble)

    # 2. Fotocasa y Habitaclia
    for portal, search_url in CONFIG["urls"].items():
        if not search_url:
            continue
        print(f"Consultando {portal} (Málaga)...")
        payload = {
            "startUrls": [{"url": search_url}],
            "maxItems": CONFIG["max_anuncios_portal"],
            "proxy": {"useApifyProxy": True}
        }
        raw_items = ejecutar_actor_apify(APIFY_ACTORS[portal], payload)
        print(f" -> {len(raw_items)} registros brutos de {portal}.")
        for raw in raw_items:
            inmueble = mapear_inmueble(raw, portal)
            if inmueble and inmueble["url"] not in urls_vistas:
                urls_vistas.add(inmueble["url"])
                propiedades.append(inmueble)

    propiedades.sort(key=lambda x: x["roi_neto"], reverse=True)
    salida = {
        "ultima_actualizacion": datetime.now(timezone.utc).isoformat(),
        "zona": CONFIG["zona_nombre"],
        "itp_aplicado_pct": round(CONFIG["itp_pct"] * 100, 1),
        "alquiler_m2_referencia": CONFIG["alquiler_m2_medio"],
        "total_inmuebles": len(propiedades),
        "inmuebles": propiedades
    }
    with open("data.json", "w", encoding="utf-8") as f:
        json.dump(salida, f, ensure_ascii=False, indent=2)
    print(f"Guardados {len(propiedades)} inmuebles en Málaga en data.json")


if __name__ == "__main__":
    main()
