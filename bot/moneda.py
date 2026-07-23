"""
Moneda y país por negocio (v74).

EL PROBLEMA
-----------
Todo el sistema nació pegado al peso chileno: `fmt_clp()` mostraba `$12.345`
(punto de miles, cero decimales) y el precio se guardaba como entero de pesos.
Eso funciona en Chile y se ve MAL en cualquier otro lado: un mexicano espera
`$1,234.50`, un español `1.234,50 €`, un gringo `$1,234.50`. Y sobre todo:
en casi todos esos países se cobra CON CENTAVOS ($9.99), cosa que en CLP no
existe.

LA REGLA DE ORO (lo que hace que esto sea seguro)
-------------------------------------------------
El precio se guarda como ENTERO en la UNIDAD MÍNIMA de la moneda:
  - CLP tiene 0 decimales -> la unidad mínima ES el peso -> 12345 = $12.345 CLP
  - USD tiene 2 decimales -> la unidad mínima es el centavo -> 999 = $9.99 USD

Consecuencia enorme: **las BDs chilenas que ya existen NO se tocan**. El entero
12345 significaba 12.345 pesos antes y sigue significando exactamente lo mismo.
Cero migración, cero riesgo de que a un negocio vivo se le multipliquen o
dividan los precios por 100 de la nada.

Nunca se usa float para plata (0.1 + 0.2 != 0.3). Siempre enteros.

OJO CON CAMBIAR DE PAÍS DESPUÉS
-------------------------------
Si un negocio pasa de CLP (0 decimales) a USD (2 decimales), el mismo entero
12345 pasaría a leerse $123.45 en vez de $12.345. Por eso `reescalar()` existe:
al cambiar la cantidad de decimales, se reescalan los precios guardados para que
el NÚMERO que el dueño ve siga siendo el mismo. Esto NO convierte tasas de
cambio (12.345 CLP no son 12,345 USD) — solo evita que los precios se
desfiguren solos. Al dueño se le avisa fuerte que revise sus precios.
"""

# Países soportados: Latinoamérica hispanohablante + España + EEUU.
#
#   moneda     — código ISO, para mostrar cuando ayuda a desambiguar
#   simbolo    — lo que ve el cliente
#   decimales  — 0 o 2. DEFINE la unidad mínima en que se guarda el entero.
#   sep_miles / sep_dec — cómo se puntúa el número en ese país
#   simbolo_atras — True si el símbolo va después (España: "9,99 €")
#
# Los decimales NO son un capricho: son los de la moneda real. CLP, PYG y COP
# se operan sin centavos en la práctica; el resto sí los usa.
PAISES = {
    "CL": {"nombre": "Chile", "emoji": "🇨🇱", "moneda": "CLP", "simbolo": "$",
           "decimales": 0, "sep_miles": ".", "sep_dec": ",", "simbolo_atras": False},
    "AR": {"nombre": "Argentina", "emoji": "🇦🇷", "moneda": "ARS", "simbolo": "$",
           "decimales": 2, "sep_miles": ".", "sep_dec": ",", "simbolo_atras": False},
    "MX": {"nombre": "México", "emoji": "🇲🇽", "moneda": "MXN", "simbolo": "$",
           "decimales": 2, "sep_miles": ",", "sep_dec": ".", "simbolo_atras": False},
    "CO": {"nombre": "Colombia", "emoji": "🇨🇴", "moneda": "COP", "simbolo": "$",
           "decimales": 0, "sep_miles": ".", "sep_dec": ",", "simbolo_atras": False},
    "PE": {"nombre": "Perú", "emoji": "🇵🇪", "moneda": "PEN", "simbolo": "S/",
           "decimales": 2, "sep_miles": ",", "sep_dec": ".", "simbolo_atras": False},
    "ES": {"nombre": "España", "emoji": "🇪🇸", "moneda": "EUR", "simbolo": "€",
           "decimales": 2, "sep_miles": ".", "sep_dec": ",", "simbolo_atras": True},
    "US": {"nombre": "Estados Unidos", "emoji": "🇺🇸", "moneda": "USD", "simbolo": "$",
           "decimales": 2, "sep_miles": ",", "sep_dec": ".", "simbolo_atras": False},
    "UY": {"nombre": "Uruguay", "emoji": "🇺🇾", "moneda": "UYU", "simbolo": "$",
           "decimales": 2, "sep_miles": ".", "sep_dec": ",", "simbolo_atras": False},
    "PY": {"nombre": "Paraguay", "emoji": "🇵🇾", "moneda": "PYG", "simbolo": "₲",
           "decimales": 0, "sep_miles": ".", "sep_dec": ",", "simbolo_atras": False},
    "BO": {"nombre": "Bolivia", "emoji": "🇧🇴", "moneda": "BOB", "simbolo": "Bs",
           "decimales": 2, "sep_miles": ".", "sep_dec": ",", "simbolo_atras": False},
    "EC": {"nombre": "Ecuador", "emoji": "🇪🇨", "moneda": "USD", "simbolo": "$",
           "decimales": 2, "sep_miles": ",", "sep_dec": ".", "simbolo_atras": False},
    "VE": {"nombre": "Venezuela", "emoji": "🇻🇪", "moneda": "VES", "simbolo": "Bs",
           "decimales": 2, "sep_miles": ".", "sep_dec": ",", "simbolo_atras": False},
    "CR": {"nombre": "Costa Rica", "emoji": "🇨🇷", "moneda": "CRC", "simbolo": "₡",
           "decimales": 2, "sep_miles": ".", "sep_dec": ",", "simbolo_atras": False},
    "GT": {"nombre": "Guatemala", "emoji": "🇬🇹", "moneda": "GTQ", "simbolo": "Q",
           "decimales": 2, "sep_miles": ",", "sep_dec": ".", "simbolo_atras": False},
    "PA": {"nombre": "Panamá", "emoji": "🇵🇦", "moneda": "USD", "simbolo": "$",
           "decimales": 2, "sep_miles": ",", "sep_dec": ".", "simbolo_atras": False},
    "DO": {"nombre": "Rep. Dominicana", "emoji": "🇩🇴", "moneda": "DOP", "simbolo": "RD$",
           "decimales": 2, "sep_miles": ",", "sep_dec": ".", "simbolo_atras": False},
    "HN": {"nombre": "Honduras", "emoji": "🇭🇳", "moneda": "HNL", "simbolo": "L",
           "decimales": 2, "sep_miles": ",", "sep_dec": ".", "simbolo_atras": False},
    "NI": {"nombre": "Nicaragua", "emoji": "🇳🇮", "moneda": "NIO", "simbolo": "C$",
           "decimales": 2, "sep_miles": ",", "sep_dec": ".", "simbolo_atras": False},
    "SV": {"nombre": "El Salvador", "emoji": "🇸🇻", "moneda": "USD", "simbolo": "$",
           "decimales": 2, "sep_miles": ",", "sep_dec": ".", "simbolo_atras": False},
    "PR": {"nombre": "Puerto Rico", "emoji": "🇵🇷", "moneda": "USD", "simbolo": "$",
           "decimales": 2, "sep_miles": ",", "sep_dec": ".", "simbolo_atras": False},
    "CU": {"nombre": "Cuba", "emoji": "🇨🇺", "moneda": "CUP", "simbolo": "$",
           "decimales": 2, "sep_miles": ",", "sep_dec": ".", "simbolo_atras": False},
}

# Si un negocio no tiene país configurado, es uno de los que ya existían: Chile.
# Esto es lo que mantiene compatibles todas las BDs viejas.
PAIS_DEFAULT = "CL"


def info(pais):
    """Datos del país. Si es desconocido o None, cae a Chile (compatibilidad)."""
    return PAISES.get((pais or "").strip().upper(), PAISES[PAIS_DEFAULT])


def decimales(pais):
    """Cuántos decimales usa la moneda de ese país (0 o 2)."""
    return info(pais)["decimales"]


def factor(pais):
    """
    Cuántas unidades mínimas entran en 1 unidad de la moneda.
    CLP -> 1 (no hay centavos). USD -> 100 (100 centavos = 1 dólar).
    """
    return 10 ** decimales(pais)


def simbolo(pais):
    return info(pais)["simbolo"]


def nombre_moneda(pais):
    return info(pais)["moneda"]


def fmt(monto_min, pais=PAIS_DEFAULT, con_moneda=False):
    """
    Formatea un entero en unidades mínimas para MOSTRARLO al cliente.

    fmt(12345, "CL")  -> "$12.345"      (CLP, sin centavos)
    fmt(999,   "US")  -> "$9.99"
    fmt(123456,"ES")  -> "1.234,56 €"
    fmt(999,   "US", con_moneda=True) -> "$9.99 USD"

    con_moneda sirve donde el símbolo solo es ambiguo (varios países usan "$").
    """
    d = info(pais)
    try:
        n = int(monto_min)
    except (TypeError, ValueError):
        n = 0

    negativo = n < 0
    n = abs(n)

    dec = d["decimales"]
    if dec:
        entera, resto = divmod(n, 10 ** dec)
        parte_dec = str(resto).rjust(dec, "0")
    else:
        entera, parte_dec = n, ""

    # separador de miles a mano: no usamos locale (depende del SO y en Windows
    # es un dolor de cabeza; además acá el separador lo manda el país del
    # NEGOCIO, no el del computador donde corre el bot).
    txt = f"{entera:,}".replace(",", "\x00").replace("\x00", d["sep_miles"])
    if dec:
        txt = f"{txt}{d['sep_dec']}{parte_dec}"

    if d["simbolo_atras"]:
        salida = f"{txt} {d['simbolo']}"
    else:
        salida = f"{d['simbolo']}{txt}"
    if negativo:
        salida = "-" + salida
    if con_moneda:
        salida = f"{salida} {d['moneda']}"
    return salida


def parse(texto, pais=PAIS_DEFAULT):
    """
    Lee lo que ESCRIBE una persona y lo convierte al entero en unidades mínimas.
    Devuelve None si no se entiende (el llamador decide qué hacer).

    Es tolerante a propósito: la gente escribe "9.99", "$9,99", "1.234,56",
    "15990", "15.990". La ambigüedad real es el punto: en Chile "15.990" son
    quince mil novecientos noventa; en EEUU "15.990" serían 15 dólares con 99.
    Se resuelve con las reglas del PAÍS del negocio, no adivinando.

    parse("9.99",   "US") -> 999
    parse("15.990", "CL") -> 15990
    parse("1.234,56","ES") -> 123456
    parse("2500",   "CL") -> 2500
    """
    if texto is None:
        return None
    if isinstance(texto, bool):
        return None

    d = info(pais)
    dec = d["decimales"]

    # números que ya vienen como número (ej: celda de Excel)
    if isinstance(texto, (int, float)):
        return int(round(float(texto) * (10 ** dec)))

    t = str(texto).strip()
    if not t:
        return None
    # sacar símbolos, espacios (incluido el duro), y el código de moneda
    for basura in ("$", "€", "₲", "₡", "S/", "RD$", "C$", "Bs", "Q", "L",
                   d["moneda"], " ", "\u00a0"):
        t = t.replace(basura, "")
    if not t:
        return None

    neg = t.startswith("-")
    if neg:
        t = t[1:]

    sep_m, sep_d = d["sep_miles"], d["sep_dec"]

    if dec == 0:
        # Sin centavos. El separador DECIMAL del país no debería aparecer, pero
        # si alguien escribe "15990,50" igual, se corta la cola: en esta moneda
        # los centavos no existen.
        if sep_d in t:
            t = t.split(sep_d)[0]
        # lo que quede de separadores es de miles: fuera
        t = t.replace(sep_m, "")
        if not t.isdigit():
            return None
        n = int(t)
        return -n if neg else n

    # con centavos: el separador decimal del país manda.
    t = t.replace(sep_m, "")
    partes = t.split(sep_d)
    if len(partes) > 2:
        return None
    entera = partes[0] or "0"
    centavos = (partes[1] if len(partes) == 2 else "").ljust(dec, "0")[:dec]
    if not entera.isdigit() or (centavos and not centavos.isdigit()):
        return None
    n = int(entera) * (10 ** dec) + int(centavos or 0)
    return -n if neg else n


def ejemplo_input(pais=PAIS_DEFAULT):
    """Un ejemplo de cómo escribir un precio en ese país, para los prompts."""
    d = info(pais)
    if d["decimales"] == 0:
        return "15990"
    return f"9{d['sep_dec']}99"


def minimo_propina(pais=PAIS_DEFAULT):
    """
    Monto mínimo de una propina, en unidades mínimas. Antes era $500 fijo
    (pesos chilenos). En una moneda con centavos, 500 unidades mínimas serían
    $5.00, que es un mínimo razonable; en CLP, $500. Se define por moneda para
    que el mínimo tenga sentido en cada lado y no sea un número al azar.
    """
    d = info(pais)
    if d["decimales"] == 0:
        # monedas sin centavos: valen "poco" por unidad
        return 500 if d["moneda"] in ("CLP",) else 1000
    return 100  # 1,00 de la moneda (1 dólar, 1 euro, etc.)


def reescalar(monto_min, pais_viejo, pais_nuevo):
    """
    Convierte un precio guardado cuando cambian los DECIMALES de la moneda, de
    forma que el NÚMERO que el dueño ve no cambie.

    CLP -> USD: 12345 (que se veía "$12.345") pasa a 1234500 (se ve "$12,345.00").
    USD -> CLP: 999 (que se veía "$9.99") pasa a 9 (se ve "$9"). Ojo: los
    centavos se pierden, no hay dónde guardarlos. Es inevitable y se avisa.

    IMPORTANTE: esto NO es una conversión de tasa de cambio. 12.345 pesos
    chilenos no son 12.345 dólares. Solo evita que los precios se desfiguren
    solos al cambiar el formato. El dueño tiene que revisar y reponer precios.
    """
    dv, dn = decimales(pais_viejo), decimales(pais_nuevo)
    if dv == dn:
        return int(monto_min)
    if dn > dv:
        return int(monto_min) * (10 ** (dn - dv))
    return int(monto_min) // (10 ** (dv - dn))


def lista_para_teclado():
    """Países ordenados por nombre, para pintar los botones de elección."""
    return sorted(PAISES.items(), key=lambda kv: kv[1]["nombre"])
