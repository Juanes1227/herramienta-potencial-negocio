# -*- coding: utf-8 -*-
"""
Evaluador de Viabilidad e Inteligencia de Mercado para Micro-negocios · Medellín
================================================================================
App en Streamlit que cruza datos financieros del usuario con datos del entorno
(arriendo comercial estimado + competencia real vía OpenStreetMap) para evaluar
si conviene abrir un negocio en una zona específica de Medellín.

Versión 1.0:
  * CAPA DE DEMANDA: estima mercado potencial e ingreso capturable (no solo costos).
  * Competencia conectada al modelo (fair-share), no solo a una alerta.
  * Tabla de arriendos curada como fuente PRIMARIA; scraping como complemento opcional.
  * Diccionario sector -> etiquetas OSM para contar competidores reales.
  * Umbral de Meses de Supervivencia Segura (MSS) AJUSTABLE (default 6).
  * Impuesto ICA (Medellín) incorporado al margen efectivo.
  * Servicios EPM e inventario inicial como inputs.

IMPORTANTE: los datos por comuna (población, estrato, arriendo/m²) son APROXIMADOS
y sirven como punto de partida editable. Refínalos con fuentes oficiales:
  - GeoMedellín (medellin.gov.co/geomedellin): catastro, estrato, uso del suelo.
  - DANE: población por manzana.
  - Lonja de Propiedad Raíz de Medellín: canon comercial real por sector.

Ejecutar:  streamlit run app.py
"""

import math
import requests
import pandas as pd
import streamlit as st

try:
    import folium
    from streamlit_folium import st_folium
    MAPA_DISPONIBLE = True
except Exception:
    MAPA_DISPONIBLE = False


st.set_page_config(
    page_title="Evaluador de Micro-negocios · Medellín",
    page_icon="🏪",
    layout="wide",
)

# =============================================================================
# 1. DATOS BASE DE COMUNAS PILOTO  (APROXIMADOS – editar con fuentes oficiales)
# =============================================================================
# estrato_dist: participación aprox. de hogares por estrato (suma ~1.0)
# arriendo_m2 : canon comercial mensual aproximado por m² (COP)
# centroide   : punto de referencia para la consulta de competencia
COMUNAS = {
    "Belén (16)": {
        "poblacion": 195_000, "area_km2": 8.78, "arriendo_m2": 35_000,
        "centroide": (6.2300, -75.6050),
        "estrato_dist": {1: 0.02, 2: 0.10, 3: 0.45, 4: 0.28, 5: 0.12, 6: 0.03},
    },
    "Laureles-Estadio (11)": {
        "poblacion": 120_000, "area_km2": 7.42, "arriendo_m2": 55_000,
        "centroide": (6.2460, -75.5950),
        "estrato_dist": {1: 0.00, 2: 0.02, 3: 0.13, 4: 0.40, 5: 0.35, 6: 0.10},
    },
    "El Poblado (14)": {
        "poblacion": 130_000, "area_km2": 13.99, "arriendo_m2": 80_000,
        "centroide": (6.2090, -75.5680),
        "estrato_dist": {1: 0.00, 2: 0.02, 3: 0.08, 4: 0.15, 5: 0.35, 6: 0.40},
    },
    "La América (12)": {
        "poblacion": 95_000, "area_km2": 3.90, "arriendo_m2": 32_000,
        "centroide": (6.2470, -75.6050),
        "estrato_dist": {1: 0.00, 2: 0.10, 3: 0.55, 4: 0.30, 5: 0.05, 6: 0.00},
    },
    "San Javier (13)": {
        "poblacion": 140_000, "area_km2": 6.69, "arriendo_m2": 25_000,
        "centroide": (6.2540, -75.6150),
        "estrato_dist": {1: 0.25, 2: 0.50, 3: 0.23, 4: 0.02, 5: 0.00, 6: 0.00},
    },
    "Aranjuez (04)": {
        "poblacion": 160_000, "area_km2": 4.86, "arriendo_m2": 22_000,
        "centroide": (6.2780, -75.5560),
        "estrato_dist": {1: 0.15, 2: 0.55, 3: 0.28, 4: 0.02, 5: 0.00, 6: 0.00},
    },
    "La Candelaria - Centro (10)": {
        "poblacion": 85_000, "area_km2": 7.38, "arriendo_m2": 50_000,
        "centroide": (6.2510, -75.5680),
        "estrato_dist": {1: 0.05, 2: 0.35, 3: 0.45, 4: 0.13, 5: 0.02, 6: 0.00},
    },
}

# =============================================================================
# 2. DICCIONARIO SECTOR -> ETIQUETAS OSM
# =============================================================================
SECTORES_OSM = {
    "Cafetería / Café de especialidad": [("amenity", "cafe")],
    "Restaurante": [("amenity", "restaurant")],
    "Comida rápida": [("amenity", "fast_food")],
    "Panadería": [("shop", "bakery")],
    "Heladería": [("amenity", "ice_cream")],
    "Bar / Cervecería": [("amenity", "bar"), ("amenity", "pub")],
    "Gimnasio": [("leisure", "fitness_centre")],
    "Peluquería / Barbería / Estética": [("shop", "hairdresser"), ("shop", "beauty")],
    "Tienda de barrio / Minimercado": [("shop", "convenience"), ("shop", "supermarket")],
    "Farmacia / Droguería": [("amenity", "pharmacy")],
    "Ropa / Boutique": [("shop", "clothes")],
    "Ferretería": [("shop", "hardware"), ("shop", "doityourself")],
    "Lavandería": [("shop", "laundry")],
    "Papelería": [("shop", "stationery")],
}

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
AREA_RADIO_500M_KM2 = math.pi * (0.5 ** 2)  # ≈ 0.7854 km²


# =============================================================================
# 3. FUNCIONES DE ENTORNO (competencia y arriendo)
# =============================================================================
@st.cache_data(ttl=3600, show_spinner=False)
def consultar_competidores(lat: float, lon: float, radio_m: int, tags: tuple):
    """Consulta Overpass (OSM) y devuelve (lista_de_lugares, error).

    Cacheado 1h para no golpear la API en cada recálculo de Streamlit.
    Cada lugar es un dict {lat, lon, nombre}.
    """
    partes = []
    for k, v in tags:
        partes.append(f'node["{k}"="{v}"](around:{radio_m},{lat},{lon});')
        partes.append(f'way["{k}"="{v}"](around:{radio_m},{lat},{lon});')
    query = f"[out:json][timeout:25];({''.join(partes)});out center tags;"

    try:
        resp = requests.post(
            OVERPASS_URL,
            data={"data": query},
            timeout=40,
            headers={"User-Agent": "MedellinBizEval/1.0 (evaluacion academica)"},
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:  # noqa: BLE001
        return None, str(e)

    lugares, vistos = [], set()
    for el in data.get("elements", []):
        if el.get("type") == "node":
            la, lo = el.get("lat"), el.get("lon")
        else:
            c = el.get("center", {})
            la, lo = c.get("lat"), c.get("lon")
        if la is None or lo is None:
            continue
        nombre = el.get("tags", {}).get("name", "Sin nombre")
        clave = (round(la, 5), round(lo, 5), nombre)
        if clave in vistos:
            continue
        vistos.add(clave)
        lugares.append({"lat": la, "lon": lo, "nombre": nombre})
    return lugares, None


def _scraping_arriendo(comuna_key: str):
    """STUB de scraping de arriendo comercial.

    Los portales inmobiliarios (Finca Raíz, Metrocuadrado, Mercado Libre)
    renderizan con JavaScript y tienen anti-bot, por lo que BeautifulSoup
    normalmente verá HTML vacío. El modelo usa la TABLA CURADA como fuente
    primaria y deja esto como complemento opcional.
    """
    try:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
            ),
            "Accept-Language": "es-CO,es;q=0.9",
        }
        url = "https://example.com/arriendos-locales-comerciales-medellin"
        resp = requests.get(url, headers=headers, timeout=15)
        resp.raise_for_status()

        from bs4 import BeautifulSoup
        soup = BeautifulSoup(resp.text, "html.parser")
        precios = []
        for nodo in soup.select(".precio"):
            txt = "".join(ch for ch in nodo.get_text() if ch.isdigit())
            if txt:
                precios.append(int(txt))
        if precios:
            return sum(precios) / len(precios)
        return None
    except Exception:
        return None


def estimar_arriendo(comuna_key: str, area_m2: float, usar_scraping: bool):
    """Devuelve (canon_total, canon_m2, fuente)."""
    base_m2 = COMUNAS[comuna_key]["arriendo_m2"]
    fuente = "Tabla curada (promedios de mercado aprox.)"
    if usar_scraping:
        scraped = _scraping_arriendo(comuna_key)
        if scraped:
            base_m2 = scraped
            fuente = "Scraping en vivo"
        else:
            fuente = "Tabla curada (scraping no disponible – fallback)"
    return base_m2 * area_m2, base_m2, fuente


# =============================================================================
# 4. MODELO FINANCIERO Y DE DEMANDA
# =============================================================================
def calcular_modelo(p: dict) -> dict:
    """Toda la lógica de negocio en una función pura para facilitar pruebas."""
    r = {}

    # Unit economics
    mc = p["precio_vta"] - p["cost_var"]
    m_pct = mc / p["precio_vta"] if p["precio_vta"] > 0 else 0.0
    ica_rate = p["ica_por_mil"] / 1000.0
    mc_efectivo = mc - p["precio_vta"] * ica_rate
    m_pct_efectivo = mc_efectivo / p["precio_vta"] if p["precio_vta"] > 0 else 0.0

    # Costos fijos y caja
    cft = p["canon"] + p["serv_epm"] + p["nomina"] + p["otros_fijos"]
    ct0 = p["cap_total"] - (p["inv_activos"] + p["cost_adecuacion"] + p["inventario_inicial"])
    mss = ct0 / cft if cft > 0 else float("inf")

    # Punto de equilibrio (con margen efectivo tras ICA)
    pe_dinero = cft / m_pct_efectivo if m_pct_efectivo > 0 else float("inf")
    pe_unidades = cft / mc_efectivo if mc_efectivo > 0 else float("inf")

    # Capa de DEMANDA
    densidad = p["poblacion"] / p["area_km2"]
    catchment = p.get("catchment_override") or densidad * AREA_RADIO_500M_KM2
    clientes_objetivo = catchment * p["target_share"] * p["tasa_captura"]
    ingreso_potencial = clientes_objetivo * p["frecuencia_mes"] * p["precio_vta"]
    ingreso_capturable = ingreso_potencial / (p["num_competidores"] + 1)
    ratio_demanda = ingreso_capturable / pe_dinero if pe_dinero not in (0, float("inf")) else 0.0

    r.update(dict(
        mc=mc, m_pct=m_pct, mc_efectivo=mc_efectivo, m_pct_efectivo=m_pct_efectivo,
        cft=cft, ct0=ct0, mss=mss, pe_dinero=pe_dinero, pe_unidades=pe_unidades,
        densidad=densidad, catchment=catchment, clientes_objetivo=clientes_objetivo,
        ingreso_potencial=ingreso_potencial, ingreso_capturable=ingreso_capturable,
        ratio_demanda=ratio_demanda,
    ))
    return r


def evaluar_alertas(p: dict, r: dict) -> list:
    """Devuelve lista de (nivel, mensaje). nivel ∈ {error, warning, success, info}."""
    alertas = []
    umbral = p["umbral_mss"]

    if r["ct0"] < 0:
        alertas.append(("error",
            "🔴 La inversión inicial (activos + adecuación + inventario) supera tu "
            "capital total. No te queda capital de trabajo para operar."))
    elif r["mss"] < umbral:
        alertas.append(("error",
            f"🔴 **Riesgo crítico de caja.** Tienes ~{r['mss']:.1f} meses de "
            f"supervivencia, por debajo del umbral de {umbral}. Tu colchón es muy "
            "bajo para absorber los costos fijos de esta zona. Reduce inversión en "
            "activos o busca un arriendo más económico."))

    if r["m_pct_efectivo"] <= 0:
        alertas.append(("error",
            "🔴 Tras el costo variable y el ICA, el margen es nulo o negativo: cada "
            "venta destruye caja. Sube el precio o baja el costo variable."))
    elif r["ratio_demanda"] < 1:
        alertas.append(("error",
            f"🔴 **Demanda insuficiente.** El ingreso mensual capturable estimado "
            f"(~${r['ingreso_capturable']:,.0f}) no alcanza el punto de equilibrio "
            f"(~${r['pe_dinero']:,.0f}). Con la competencia actual, la zona no "
            "sostendría el negocio."))

    if p["num_competidores"] > 5 and r["m_pct_efectivo"] < 0.40:
        alertas.append(("warning",
            f"🟠 **Saturación de mercado.** {p['num_competidores']} competidores en "
            "500 m y margen efectivo < 40%. Riesgo elevado de guerra de precios."))

    if 1 <= r["ratio_demanda"] < 1.5:
        alertas.append(("warning",
            f"🟠 **Demanda ajustada.** Cubres el punto de equilibrio solo ~"
            f"{r['ratio_demanda']:.2f}x. Poco margen de error en la captación."))

    if r["ct0"] >= 0 and r["mss"] >= umbral and r["m_pct_efectivo"] > 0 and r["ratio_demanda"] >= 1.5:
        alertas.append(("success",
            f"🟢 **Estructura saludable.** ~{r['mss']:.1f} meses de colchón de caja y "
            f"demanda capturable ~{r['ratio_demanda']:.2f}x el punto de equilibrio. "
            "Base razonable para la etapa de tracción inicial."))

    if not alertas:
        alertas.append(("info", "Sin alertas activas con los parámetros actuales."))
    return alertas


# =============================================================================
# 5. UTILIDADES DE FORMATO
# =============================================================================
def cop(x) -> str:
    """Formatea a pesos colombianos: 1234567 -> $1.234.567"""
    if x == float("inf"):
        return "∞"
    return f"${x:,.0f}".replace(",", ".")


# =============================================================================
# 6. INTERFAZ – BARRA LATERAL (parámetros)
# =============================================================================
st.sidebar.title("⚙️ Parámetros del negocio")

st.sidebar.subheader("📍 Ubicación")
comuna_key = st.sidebar.selectbox("Comuna piloto", list(COMUNAS.keys()))
comuna = COMUNAS[comuna_key]

usar_coords = st.sidebar.checkbox("Usar coordenadas personalizadas", value=False)
if usar_coords:
    lat = st.sidebar.number_input("Latitud", value=float(comuna["centroide"][0]), format="%.6f")
    lon = st.sidebar.number_input("Longitud", value=float(comuna["centroide"][1]), format="%.6f")
else:
    lat, lon = comuna["centroide"]

sector = st.sidebar.selectbox("Sector del negocio", list(SECTORES_OSM.keys()))

st.sidebar.subheader("💰 Capital e inversión")
cap_total = st.sidebar.number_input(
    "Capital total disponible (máx. 30M)", min_value=0, max_value=30_000_000,
    value=30_000_000, step=500_000)
inv_activos = st.sidebar.number_input("Inversión en activos (equipos/muebles)", 0, value=8_000_000, step=250_000)
cost_adecuacion = st.sidebar.number_input("Adecuación y legalización", 0, value=4_000_000, step=250_000)
inventario_inicial = st.sidebar.number_input("Inventario inicial", 0, value=3_000_000, step=250_000)

st.sidebar.subheader("🏷️ Unit economics")
precio_vta = st.sidebar.number_input("Precio de venta promedio (ticket)", 0, value=12_000, step=500)
cost_var = st.sidebar.number_input("Costo variable unitario", 0, value=5_000, step=500)
ica_por_mil = st.sidebar.number_input(
    "ICA (por mil sobre ingresos)", 0.0, 15.0, value=7.0, step=0.5,
    help="Industria y Comercio en Medellín. Comercio ~7‰; algunos servicios difieren. "
         "Si estás en Régimen Simple, ajústalo.")

st.sidebar.subheader("🏠 Local y costos fijos")
area_local = st.sidebar.number_input("Área del local (m²)", 1, value=40, step=5)
usar_scraping = st.sidebar.checkbox("Intentar scraping de arriendo", value=False,
    help="Por defecto se usa la tabla curada. El scraping suele fallar por JS/anti-bot.")
canon_total, canon_m2, fuente_arriendo = estimar_arriendo(comuna_key, area_local, usar_scraping)
canon_override = st.sidebar.number_input(
    "Canon mensual (editable)", 0, value=int(canon_total), step=100_000,
    help=f"Sugerido: {cop(canon_total)} ({cop(canon_m2)}/m² · {fuente_arriendo})")
serv_epm = st.sidebar.number_input("Servicios EPM (tarifa comercial)", 0, value=400_000, step=50_000)
nomina = st.sidebar.number_input("Nómina mensual", 0, value=1_300_000, step=100_000)
otros_fijos = st.sidebar.number_input("Otros fijos (internet, software, contador)", 0, value=600_000, step=50_000)

st.sidebar.subheader("📊 Demanda")
estratos_objetivo = st.sidebar.multiselect(
    "Estratos objetivo", options=[1, 2, 3, 4, 5, 6], default=[3, 4],
    help="Define el poder adquisitivo de tu cliente. Pondera la demanda por la "
         "composición de estrato de la comuna.")
tasa_captura = st.sidebar.slider(
    "Tasa de captación (% del público objetivo)", 0.0, 0.30, 0.05, 0.01,
    help="Qué fracción del público objetivo del área te visitaría alguna vez.")
frecuencia_mes = st.sidebar.number_input(
    "Frecuencia de compra (veces/mes por cliente)", 0.1, 30.0, 2.0, 0.5)

st.sidebar.subheader("🎯 Reglas de decisión")
umbral_mss = st.sidebar.slider("Umbral mínimo de MSS (meses)", 1, 12, 6)

target_share = sum(comuna["estrato_dist"].get(e, 0) for e in estratos_objetivo)

# =============================================================================
# 7. CONSULTA DE COMPETENCIA (Overpass)
# =============================================================================
radio_m = 500
with st.spinner("Consultando competidores en OpenStreetMap..."):
    lugares, error_osm = consultar_competidores(lat, lon, radio_m, tuple(SECTORES_OSM[sector]))
num_competidores = len(lugares) if lugares is not None else 0

# =============================================================================
# 8. CÁLCULO DEL MODELO
# =============================================================================
params = dict(
    cap_total=cap_total, inv_activos=inv_activos, cost_adecuacion=cost_adecuacion,
    inventario_inicial=inventario_inicial, precio_vta=precio_vta, cost_var=cost_var,
    ica_por_mil=ica_por_mil, canon=canon_override, serv_epm=serv_epm, nomina=nomina,
    otros_fijos=otros_fijos, poblacion=comuna["poblacion"], area_km2=comuna["area_km2"],
    target_share=target_share, tasa_captura=tasa_captura, frecuencia_mes=frecuencia_mes,
    num_competidores=num_competidores, umbral_mss=umbral_mss, catchment_override=None,
)
res = calcular_modelo(params)

# =============================================================================
# 9. INTERFAZ – PANEL PRINCIPAL
# =============================================================================
st.title("🏪 Evaluador de Micro-negocios · Medellín")
st.caption(
    f"Sector: **{sector}**  ·  Zona: **{comuna_key}**  ·  "
    f"Competidores en {radio_m} m: **{num_competidores}**  ·  "
    f"Estratos objetivo: **{', '.join(map(str, estratos_objetivo)) or '—'}**"
)
if error_osm:
    st.warning(f"No se pudo consultar OpenStreetMap (se asume 0 competidores): {error_osm}")

tab_res, tab_geo, tab_alertas = st.tabs(["📈 Resultados", "🗺️ Análisis geográfico", "⚠️ Alertas de riesgo"])

# ---- TAB RESULTADOS ----
with tab_res:
    st.subheader("Unit economics")
    c1, c2, c3 = st.columns(3)
    c1.metric("Margen de contribución", cop(res["mc"]),
              help="MC = Precio – Costo variable")
    c2.metric("Margen %", f"{res['m_pct']*100:.1f}%")
    c3.metric("Margen % efectivo (post-ICA)", f"{res['m_pct_efectivo']*100:.1f}%",
              help="Descuenta el ICA sobre el ingreso.")

    st.subheader("Estructura de costos y caja")
    c1, c2, c3 = st.columns(3)
    c1.metric("Costo fijo mensual (CFT)", cop(res["cft"]))
    c2.metric("Capital de trabajo inicial (CT₀)", cop(res["ct0"]),
              help="Capital – (activos + adecuación + inventario)")
    mss_txt = "∞" if res["mss"] == float("inf") else f"{res['mss']:.1f} meses"
    c3.metric("Meses de supervivencia (MSS)", mss_txt,
              delta=f"umbral {umbral_mss}",
              delta_color="normal" if res["mss"] >= umbral_mss else "inverse")

    st.subheader("Punto de equilibrio")
    c1, c2 = st.columns(2)
    c1.metric("PE en dinero / mes", cop(res["pe_dinero"]))
    pe_u = "∞" if res["pe_unidades"] == float("inf") else f"{res['pe_unidades']:,.0f}".replace(",", ".")
    c2.metric("PE en unidades / mes", pe_u)

    st.divider()
    st.subheader("📊 Demanda estimada (lado del mercado)")
    st.caption(
        "Aproximación de primer orden: población del radio de 500 m × participación "
        "del estrato objetivo × tasa de captación × frecuencia × ticket, repartido "
        "entre los competidores (fair-share)."
    )
    c1, c2, c3 = st.columns(3)
    c1.metric("Clientes potenciales / mes", f"{res['clientes_objetivo']:,.0f}".replace(",", "."))
    c2.metric("Ingreso capturable / mes", cop(res["ingreso_capturable"]))
    c3.metric("Demanda vs. punto de equilibrio", f"{res['ratio_demanda']:.2f}x",
              help="≥1.5x cómodo · 1–1.5x ajustado · <1x insuficiente",
              delta_color="normal" if res["ratio_demanda"] >= 1.5 else "inverse",
              delta="objetivo ≥ 1.5x")

    with st.expander("ℹ️ Cómo se calcula la demanda (y sus límites)"):
        st.markdown(
            f"""
- **Población del área (catchment):** densidad {res['densidad']:,.0f} hab/km² ×
  {AREA_RADIO_500M_KM2:.3f} km² → **{res['catchment']:,.0f} hab**.
- **Participación de estrato objetivo en la comuna:** **{target_share*100:.0f}%**.
- **Tasa de captación:** {tasa_captura*100:.0f}% · **Frecuencia:** {frecuencia_mes}/mes.
- **Fair-share de competencia:** ingreso ÷ (competidores + 1).

> Es una estimación, no una verdad. La densidad uniforme subestima corredores
> comerciales y sobreestima laderas. Calibrala contra ventas reales de negocios
> comparables apenas tengas el dato.
            """
        )

# ---- TAB GEOGRÁFICO ----
with tab_geo:
    st.subheader("Competencia en el radio de 500 m")
    cc1, cc2, cc3 = st.columns(3)
    cc1.metric("Competidores detectados", num_competidores)
    cc2.metric("Arriendo estimado", cop(canon_m2) + "/m²")
    cc3.metric("Canon del local", cop(canon_override))
    st.caption(f"Fuente de arriendo: {fuente_arriendo}")

    if MAPA_DISPONIBLE:
        m = folium.Map(location=[lat, lon], zoom_start=15, tiles="cartodbpositron")
        folium.Circle([lat, lon], radius=radio_m, color="#2b6cb0",
                      fill=True, fill_opacity=0.08, weight=2).add_to(m)
        folium.Marker([lat, lon], tooltip="Local propuesto",
                      icon=folium.Icon(color="blue", icon="star")).add_to(m)
        for lugar in (lugares or []):
            folium.CircleMarker(
                [lugar["lat"], lugar["lon"]], radius=5, color="#c53030",
                fill=True, fill_opacity=0.9, tooltip=lugar["nombre"]).add_to(m)
        st_folium(m, height=460, use_container_width=True)
    else:
        st.info("Instala `folium` y `streamlit-folium` para ver el mapa interactivo.")
        df_pts = pd.DataFrame([{"lat": lat, "lon": lon}] +
                              [{"lat": l["lat"], "lon": l["lon"]} for l in (lugares or [])])
        st.map(df_pts)

    st.subheader(f"Composición de estrato · {comuna_key}")
    df_estrato = pd.DataFrame({
        "Estrato": [str(k) for k in comuna["estrato_dist"].keys()],
        "Participación": list(comuna["estrato_dist"].values()),
    }).set_index("Estrato")
    st.bar_chart(df_estrato)

    if lugares:
        with st.expander(f"Ver lista de {num_competidores} competidores"):
            st.dataframe(pd.DataFrame(lugares)[["nombre", "lat", "lon"]],
                         use_container_width=True, hide_index=True)

# ---- TAB ALERTAS ----
with tab_alertas:
    st.subheader("⚠️ Semáforo de decisión")
    for nivel, mensaje in evaluar_alertas(params, res):
        getattr(st, nivel)(mensaje)

    st.divider()
    st.caption(
        "Reglas: 🔴 MSS < umbral, CT₀ negativo, margen efectivo ≤ 0, o demanda "
        "capturable < punto de equilibrio  ·  🟠 >5 competidores con margen <40%, "
        "o demanda 1–1.5x  ·  🟢 MSS ≥ umbral y demanda ≥ 1.5x."
    )

st.divider()
st.caption(
    "⚠️ Datos de comunas (población, estrato, arriendo) APROXIMADOS y editables. "
    "Refinar con GeoMedellín, DANE y la Lonja de Medellín. Esta herramienta apoya "
    "la decisión; no la reemplaza."
)
