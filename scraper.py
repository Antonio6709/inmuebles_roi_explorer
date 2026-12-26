import os
import json
import requests
from datetime import datetime, timezone

# ==============================================================================
# CONFIGURACIÓN MÁLAGA (Puedes ajustar el alquiler/m² o añadir más URLs)
# ==============================================================================
CONFIG = {
    "zona_nombre": "Málaga",
    "itp_pct": 0.07,                  # 7% ITP general en Andalucía
    "gastos_notaria_reg_pct": 0.015,  # 1.5% aprox. notaría, registro y gestoría
    "alquiler_m2_medio": 14.5,        # €/m² mensual medio en Málaga
    "gastos_anuales_pct_renta": 0.15, # 15% del alquiler anual (IBI, comunidad, seguro)
    "max_anuncios_portal": 40,        # Límite diario por portal para mantener coste 0 €
    "centro_lat": 36.7213,            # Centro de Málaga (fallback si falta GPS)
    "centro_lng": -4.4214,
    "urls": {
        "Idealista": "https://www.idealista.com/venta-viviendas/malaga-malaga/",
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
        r.raise_for_status()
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

def mapear_inmueble(item: dict, portal: str):
    precio = item.get("price") or item.get("priceInfo", {}).get("price", {}).get("amount")
    m2 = item.get("size") or item.get("surface") or item.get("squareMeters")
    try:
        precio, m2 = float(precio), float(m2)
    except (TypeError, ValueError):
        return None
    if precio < 20000 or m2 < 15:
        return None

    lat = item.get("latitude") or item.get("lat") or item.get("coordinates", {}).get("latitude") or CONFIG["centro_lat"]
    lng = item.get("longitude") or item.get("lng") or item.get("coordinates", {}).get("longitude") or CONFIG["centro_lng"]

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

    return {
        "id": f"{portal.lower()}_{item.get('propertyCode') or item.get('id') or abs(hash(url))}",
        "portal": portal,
        "titulo": item.get("suggestedTexts", {}).get("title") or item.get("title") or f"Vivienda en {CONFIG['zona_nombre']}",
        "ubicacion": item.get("neighborhood") or item.get("district") or item.get("address") or CONFIG["zona_nombre"],
        "precio": round(precio),
        "m2": round(m2),
        "precio_m2": round(precio / m2),
        "habitaciones": int(item.get("rooms") or item.get("bedrooms") or 0),
        "estado": normalizar_estado(item.get("status") or item.get("conservation")),
        "lat": float(lat),
        "lng": float(lng),
        "url": url,
        "imagen": imagen,
        "fecha": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        **metricas
    }

def main():
    propiedades, urls_vistas = [], set()
    for portal, search_url in CONFIG["urls"].items():
        if not search_url:
            continue
        print(f"Consultando {portal}...")
        payload = {
            "startUrls": [{"url": search_url}],
            "maxItems": CONFIG["max_anuncios_portal"],
            "proxy": {"useApifyProxy": True}
        }
        for raw in ejecutar_actor_apify(APIFY_ACTORS[portal], payload):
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
    print(f"Guardados {len(propiedades)} inmuebles en data.json")

if __name__ == "__main__":
    main()