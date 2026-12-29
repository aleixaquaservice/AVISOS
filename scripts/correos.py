"""Envía correos cuando cambia la alerta NARANJA o ROJA de una delegación.

Reglas (acordadas con PRL):
  - Entra en NARANJA                      -> Para: responsables de la delegación · CC: su responsable PRL
  - Sigue en NARANJA y cambian las horas  -> Para: responsables · CC: su PRL
  - Entra en ROJA o cambian sus horas     -> Para: solo su responsable PRL
  - Baja de ROJA a NARANJA                -> Para: responsables · CC: su PRL
  - Baja de NARANJA a amarilla/verde      -> no se envía
Se vigilan los avisos de hoy y mañana (hora local) de lluvia, tormenta, viento, nieve y calor.

Datos:
  - Centros y zonas: se leen de index.html (bloque centros-data), la misma fuente que la web.
  - Destinatarios: secreto DESTINATARIOS (JSON {"NOMBRE EN DASHBOARD": {"para": [...], "prl": [...]}}).
    Nunca se escriben correos en el repositorio ni en el registro (el repositorio es público).
  - Estado anterior: estado_correos.json (solo nombres de centros y niveles, sin correos).

Envío (por orden de preferencia):
  1. Microsoft Graph (OAuth): MS_TENANT_ID, MS_CLIENT_ID, MS_CLIENT_SECRET, MAIL_FROM
  2. SMTP (Gmail u Outlook): SMTP_USER, SMTP_PASSWORD (contraseña de aplicación). El servidor se deduce del correo
     (@gmail.com -> smtp.gmail.com); opcional SMTP_HOST, SMTP_PORT, MAIL_FROM
  Sin credenciales funciona en modo simulación: registra qué se enviaría, sin enviar nada.

Prueba: PRUEBA=true envía un ejemplo de alerta roja por técnico PRL a CORREO_PRUEBA y no toca el estado.
        Si CORREO_PRUEBA vale "tecnicos", cada ejemplo (alerta roja) se envía a su técnico PRL real.
        Si vale "responsables", se envía una alerta naranja de ejemplo por técnico a los responsables reales (PRL en copia).
        Añadiendo ":nombre" (p. ej. "responsables:bryan") solo se prueba la zona de ese técnico.
        Si vale "naranja:correo1,correo2", se envía un ejemplo de alerta naranja solo a esas direcciones.
        Si vale "planta:correo1,correo2", igual, pero con un centro de producción de ejemplo.
        "roja:correo" y "planta-roja:correo" hacen lo mismo con una alerta roja.
        Si vale "cuatro:correo1,correo2", se envían los cuatro ejemplos: naranja y roja, de delegación y de producción.
"""
import json, os, re, sys, smtplib, unicodedata, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr
from zoneinfo import ZoneInfo

WEB = "https://bryanramos0112.github.io/AVISOS/"
NOMBRE_REMITENTE = "No responder · Avisos meteorológicos"
RANK = {"amarillo": 1, "naranja": 2, "rojo": 3}
CUENTAN = {"lluvias", "tormentas", "vientos", "nevadas", "nieve", "lluvia", "viento", "tormenta", "nevada",
           "temperaturas maximas", "temperatura maxima", "altas temperaturas", "calor"}
FEN_PT = {"lluvias": "Precipitação", "tormentas": "Trovoada", "vientos": "Vento", "nevadas": "Neve",
          "temperaturas maximas": "Tempo quente"}
NIV_PT = {"amarillo": "amarelo", "naranja": "laranja", "rojo": "vermelho"}
CALOR = {"temperaturas maximas", "temperatura maxima", "altas temperaturas", "calor"}

# Medidas de alerta NARANJA por colectivo (las mismas que muestra el panel)
MEDCOL = {
 "es": {
  "todos": {
   "t": "TODOS LOS PUESTOS",
   "L": [
    "Estar atentos a la AEMET y a los comunicados Aquasalud.",
    "Los responsables estarán en contacto con sus colaboradores.",
    "Informar de cualquier incidencia al responsable y llevar el móvil cargado y operativo.",
    "Si hay que desplazarse: poder llegar a un sitio seguro en 25/30 minutos, revisar la ruta, priorizar autovías o autopistas, moderar la velocidad, aumentar la distancia de seguridad y evitar zonas inundables, barrancos, ríos, pantanos, túneles y pasos subterráneos."
   ]
  },
  "rep": {
   "t": "REPARTIDORES",
   "L": [
    "Extremar la precaución al subir y bajar del camión y al mover botellas sobre suelo mojado, sobre todo en rampas y escaleras.",
    "Si el acceso a un cliente no es seguro, no entrar y avisar al responsable."
   ]
  },
  "insta": {
   "t": "INSTALADORES E INSTALADORES POU",
   "L": [
    "Extremar la precaución al bajar del vehículo y al trasladar el equipo hasta el cliente, por el riesgo de resbalones.",
    "Secarse las manos y comprobar que el equipo no se ha mojado en el traslado antes de conectarlo."
   ]
  },
  "comer": {
   "t": "ÁREA COMERCIAL",
   "L": [
    "Priorizar las llamadas telefónicas.",
    "Si es posible, visitar zonas sin aviso o en alerta amarilla. En zona naranja, extremar la precaución en los desplazamientos."
   ]
  },
  "tienda": {
   "t": "AQUASTORE",
   "L": [
    "Seguir las indicaciones de seguridad del centro comercial.",
    "Evitar los aparcamientos subterráneos."
   ]
  },
  "alma": {
   "t": "ALMACENES",
   "L": [
    "Cargar y descargar en muelles cubiertos o en el interior siempre que sea posible.",
    "Asegurar el material del exterior que pueda volar (palets, plásticos, lonas).",
    "Señalizar las zonas mojadas e informar de goteras."
   ]
  },
  "planta": {
   "t": "CENTROS DE PRODUCCIÓN",
   "L": [
    "Evitar los trabajos en el exterior, como sacar residuos, mientras llueva con fuerza o haya tormenta.",
    "Asegurar el material del exterior que se pueda soltar.",
    "Señalizar las zonas mojadas y los pasos de carretillas, e informar de goteras.",
    "No utilizar máquinas o equipos eléctricos que se hayan mojado."
   ]
  },
  "ofi": {
   "t": "OFICINAS, ADMINISTRACIÓN Y CALL CENTER",
   "L": [
    "Teletrabajo obligatorio para quienes su trabajo lo permita."
   ]
  },
  "ext": {
   "t": "EMPRESAS EXTERNAS",
   "L": [
    "Informarles de la alerta y de las medidas del centro."
   ]
  },
  "comun": {
   "t": "TODOS LOS COLECTIVOS",
   "C": [
    "Recordar las buenas prácticas frente al calor en la reunión diaria.",
    "Estar atentos a la AEMET y a los comunicados Aquasalud.",
    "Responsables en contacto continuo con sus colaboradores."
   ]
  },
  "inst": {
   "t": "INSTALADORES, INSTALADORES POU Y REPARTIDORES",
   "C": [
    "Repartos con más botellas por cliente a primera y última hora. Avisos de 1 o 2 botellas en las horas centrales.",
    "Hidratación frecuente con agua fresca (botella térmica y nevera del vehículo).",
    "Pausas con aire acondicionado en el vehículo.",
    "Evitar instalaciones en tejados o en exterior en las horas centrales."
   ]
  },
  "com": {
   "t": "ÁREA COMERCIAL",
   "C": [
    "Concentrar las visitas a primera hora de la mañana o a última de la tarde.",
    "Hidratación frecuente y evitar largos desplazamientos a pie en las horas centrales."
   ]
  },
  "aqua": {
   "t": "AQUASTORE",
   "C": [
    "Desplazamientos al trabajo: evitar caminar al sol en las horas centrales y llevar agua.",
    "Recepción de mercancía: si el muelle de carga es exterior, hacerla a primera o a última hora.",
    "Agua fresca disponible para el personal en la tienda.",
    "Si falla la climatización del centro, avisar a la gerencia del centro y al responsable."
   ]
  },
  "prod": {
   "t": "CENTROS DE PRODUCCIÓN Y ALMACENEROS",
   "C": [
    "Ventilación o climatización en naves y almacenes.",
    "Agua fresca disponible y pausas en zonas frescas.",
    "Las tareas de mayor esfuerzo físico, a primera y última hora."
   ]
  }
 },
 "pt": {
  "comun": {
   "t": "TODOS OS COLETIVOS",
   "L": [
        "Estar atentos ao IPMA e aos comunicados Aquasalud.",
    "Os responsáveis estarão em contacto com os seus colaboradores."
   ],
   "C": [
    "Relembrar as boas práticas perante o calor na reunião diária.",
    "Estar atentos ao IPMA e aos comunicados Aquasalud.",
    "Responsáveis em contacto contínuo com os seus colaboradores."
   ]
  },
  "inst": {
   "t": "INSTALADORES, INSTALADORES POU E DISTRIBUIDORES",
   "L": [
    "Conseguir chegar a um local seguro em 25/30 minutos.",
    "Não circular por zonas inundáveis, ravinas, leitos de rios nem passagens subterrâneas.",
    "Reduzir a velocidade e aumentar a distância de segurança. Com vento forte, cuidado com veículos altos e pontes.",
    "Fixar a carga e não manusear garrafas em rampas ou zonas escorregadias.",
    "Dar prioridade às entregas urgentes e adiar as instalações no exterior ou em altura.",
    "Instaladores POU: com trovoada, não fazer ligações elétricas nem de água no exterior ou em zonas molhadas. Adiar a instalação se o ponto de trabalho não estiver seco e protegido.",
    "Levar o telemóvel carregado e estar contactável pelo responsável."
   ],
   "C": [
    "Entregas com mais garrafas por cliente à primeira e à última hora; pedidos de 1 ou 2 garrafas nas horas centrais.",
    "Hidratação frequente com água fresca (garrafa térmica e geleira do veículo).",
    "Pausas com ar condicionado no veículo.",
    "Evitar instalações em telhados ou no exterior nas horas centrais."
   ]
  },
  "com": {
   "t": "ÁREA COMERCIAL",
   "L": [
    "Dar prioridade às visitas telefónicas ou à distância e adiar as presenciais que não sejam imprescindíveis.",
    "Se for preciso deslocar-se: evitar zonas inundáveis e passagens subterrâneas e reduzir a velocidade.",
    "Informar o responsável do percurso previsto."
   ],
   "C": [
    "Concentrar as visitas ao início da manhã ou ao fim da tarde.",
    "Hidratação frequente e evitar longas deslocações a pé nas horas centrais."
   ]
  },
  "aqua": {
   "t": "AQUASTORE",
   "L": [
    "Seguir sempre as indicações da segurança e da gerência do centro comercial, que podem decidir fechar acessos ou o próprio centro.",
    "Deslocações para o trabalho: sair com tempo, evitar zonas inundáveis e passagens subterrâneas e avisar o responsável se não for possível chegar em segurança.",
    "Não usar os parques de estacionamento subterrâneos do centro se houver risco de inundação; estacionar à superfície ou em pisos altos.",
    "Receção de mercadoria: coordenar com o centro e com a logística; adiar a descarga se o cais ou a zona de carga forem exteriores e não forem seguros.",
    "Estar atentos à evolução e às indicações do responsável."
   ],
   "C": [
    "Deslocações para o trabalho: evitar caminhar ao sol nas horas centrais e levar água.",
    "Receção de mercadoria: se o cais de carga for exterior, fazê-la ao início ou ao fim do dia.",
    "Água fresca disponível para o pessoal na loja.",
    "Se a climatização do centro falhar, avisar a gerência do centro e o responsável."
   ]
  },
  "prod": {
   "t": "CENTROS DE PRODUÇÃO E ARMAZENISTAS",
   "L": [
    "Verificar escoamentos, coberturas e acessos. Sinalizar zonas escorregadias.",
    "Fixar ou retirar o material exterior que possa voar (paletes, plásticos, lonas).",
    "Precaução na carga e descarga de camiões e no uso de empilhadores no exterior.",
    "Coordenar com a logística os possíveis atrasos nas entradas e saídas de mercadoria."
   ],
   "C": [
    "Ventilação ou climatização em naves e armazéns.",
    "Água fresca disponível e pausas em zonas frescas.",
    "As tarefas de maior esforço físico, ao início e ao fim do dia."
   ]
  }
 }
}
COLS = {"delegacion": ["todos", "rep", "insta", "comer", "alma", "ofi", "ext", "comun", "inst", "com", "prod"], "planta": ["todos", "planta", "alma", "ofi", "ext", "comun", "prod"], "aquastore": ["todos", "tienda", "ext", "comun", "aqua"]}
ALM = {"es": "ALMACENEROS (mismas medidas que centros de producción)", "pt": "ARMAZENISTAS (mesmas medidas que os centros de produção)"}


def tipo_centro(nombre):
    n = nombre.upper()
    return "planta" if "CENTRO PRODUCCI" in n else ("aquastore" if "AQUASTORE" in n else "delegacion")


# Medidas de alerta ROJA de la guía de PRL (las mismas que muestra el panel)
MEDIDAS = {
    "es": {
        ("L", 2): [                   "Quien no pueda teletrabajar: poder llegar a un sitio seguro en 25/30 minutos.",
                   "Alejarse de zonas inundables, cerca de barrancos, ríos, pantanos.",
                   "No atravesar túneles inundables o pasos subterráneos.",
                   "Estar atentos a la AEMET y a los comunicados Aquasalud.",
                   "Los responsables estarán en contacto con sus colaboradores."],
        ("L", 3): ["Aquaservice paraliza su actividad.",
                   "Todas las personas permanecen en un lugar seguro.",
                   "Se paralizan los trabajos de empresas externas: los responsables de contratación deben contactar con ellas."],
        ("C", 2): ["Recordar las buenas prácticas frente al calor en la reunión diaria.",
                   "Repartos con más botellas por cliente a primera y última hora; avisos de 1 o 2 botellas en las horas centrales.",
                   "Estar atentos a la AEMET y a los comunicados Aquasalud.",
                   "Responsables en contacto continuo con sus colaboradores."],
        ("C", 3): ["En las horas de alerta roja: zonas seguras de trabajo (vehículo fresco o sitio cubierto).",
                   "Muy buena hidratación: agua fresca en abundancia (botella térmica, nevera del vehículo).",
                   "Bebida isotónica en las cargas intermedias.",
                   "Pausas con aire acondicionado cuando haga falta.",
                   "Refrescarse cara y pelo con un botellín de agua.",
                   "Evitar comidas copiosas y pesadas.",
                   "Avisar al superior ante cualquier malestar."],
    },
    "pt": {
        ("L", 2): [                   "Quem não puder teletrabalhar: conseguir chegar a um local seguro em 25/30 minutos.",
                   "Afastar-se de zonas inundáveis, perto de ravinas, rios e barragens.",
                   "Não atravessar túneis inundáveis nem passagens subterrâneas.",
                   "Estar atentos ao IPMA e aos comunicados Aquasalud.",
                   "Os responsáveis estarão em contacto com os seus colaboradores."],
        ("L", 3): ["A Aquaservice paralisa a sua atividade.",
                   "Todas as pessoas permanecem num local seguro.",
                   "Paralisam-se os trabalhos das empresas externas: os responsáveis de contratação devem contactá-las."],
        ("C", 2): ["Relembrar as boas práticas perante o calor na reunião diária.",
                   "Entregas com mais garrafas por cliente à primeira e à última hora; pedidos de 1 ou 2 garrafas nas horas centrais.",
                   "Estar atentos ao IPMA e aos comunicados Aquasalud.",
                   "Responsáveis em contacto contínuo com os seus colaboradores."],
        ("C", 3): ["Nas horas de alerta vermelho: zonas seguras de trabalho (veículo fresco ou local coberto).",
                   "Muito boa hidratação: água fresca em abundância (garrafa térmica, geleira do veículo).",
                   "Bebida isotónica nas cargas intermédias.",
                   "Pausas com ar condicionado quando for preciso.",
                   "Refrescar a cara e o cabelo com uma garrafinha de água.",
                   "Evitar refeições copiosas e pesadas.",
                   "Avisar o superior perante qualquer mal-estar."],
    },
}


def norm(s):
    s = unicodedata.normalize("NFD", s or "")
    return re.sub(r"\s+", " ", "".join(c for c in s if unicodedata.category(c) != "Mn")).lower().strip()


def log(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------- datos
def cargar_centros(index_path):
    html = open(index_path, encoding="utf-8").read()
    m = re.search(r'id="centros-data">(.*?)</script>', html, re.S)
    return json.loads(m.group(1))


def cargar_destinatarios():
    raw = os.environ.get("DESTINATARIOS", "").strip()
    if not raw:
        return {}
    d = json.loads(raw)
    out = {}
    for nombre, v in d.items():
        para = [e.strip().lower() for e in v.get("para", []) if e and "@" in e]
        prl = [e.strip().lower() for e in v.get("prl", []) if e and "@" in e]
        out[norm(nombre)] = {"para": list(dict.fromkeys(para)), "prl": list(dict.fromkeys(prl))}
    return out


def buscar_dest(dest, nombre):
    """Destinatarios de un centro. Admite el nombre sin el prefijo de ciudad (p. ej. 'CENTRO PRODUCCIÓN INGENIO'
    para 'LAS PALMAS. CENTRO PRODUCCIÓN INGENIO'), por si DESTINATARIOS usa el nombre antiguo."""
    d = dest.get(norm(nombre))
    if d is None and ". " in nombre:
        d = dest.get(norm(nombre.split(". ", 1)[1]))
    return d


def avisos_centro(c, avisos, desde, hasta):
    z = norm(c["zona"])
    res = []
    for a in avisos:
        if norm(a["zona"]) != z or norm(a["fenomeno"]) not in CUENTAN:
            continue
        niv = RANK.get(norm(a["nivel"]), 0)
        ini, fin = datetime.fromisoformat(a["inicio"]), datetime.fromisoformat(a["fin"])
        if fin <= desde or ini >= hasta:
            continue
        res.append({"fenomeno": a["fenomeno"], "nivel": norm(a["nivel"]), "rank": niv,
                    "inicio": ini.isoformat(), "fin": fin.isoformat()})
    res.sort(key=lambda a: (a["inicio"], -a["rank"]))
    return res


def firma(lista):
    return sorted({(a["fenomeno"], a["nivel"], a["inicio"], a["fin"]) for a in lista if a["rank"] >= 2})


def ha_cambiado(nueva, vieja, ahora):
    nueva, vieja = {tuple(x) for x in nueva}, {tuple(x) for x in vieja}
    if nueva - vieja:  # aviso nuevo o con horas distintas
        return True
    # un aviso que había y desaparece antes de terminar = se ha acortado o anulado
    return any(datetime.fromisoformat(x[3]) > ahora for x in vieja - nueva)


# ---------------------------------------------------------------- textos
def fmt_hora(iso, tz, pt):
    d = datetime.fromisoformat(iso).astimezone(tz)
    dias = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"] if not pt else ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
    return f"{dias[d.weekday()]} {d:%d/%m %H:%M}"


def textos(tipo, pt):
    if pt:
        return {
            "naranja": ("ALERTA LARANJA", "PREPARADOS · precauções"),
            "cambio_naranja": ("ALTERAÇÃO NO ALERTA LARANJA", "PREPARADOS · precauções"),
            "baja_naranja": ("PASSA DE VERMELHO A LARANJA", "PREPARADOS · precauções"),
            "roja": ("ALERTA VERMELHO", "PARALISAÇÃO · atividade paralisada"),
            "cambio_roja": ("ALTERAÇÃO NO ALERTA VERMELHO", "PARALISAÇÃO · atividade paralisada"),
        }[tipo]
    return {
        "naranja": ("ALERTA NARANJA", "PREPARADOS · precauciones"),
        "cambio_naranja": ("CAMBIO EN LA ALERTA NARANJA", "PREPARADOS · precauciones"),
        "baja_naranja": ("BAJA DE ROJA A NARANJA", "PREPARADOS · precauciones"),
        "roja": ("ALERTA ROJA", "PARALIZACIÓN · actividad paralizada"),
        "cambio_roja": ("CAMBIO EN LA ALERTA ROJA", "PARALIZACIÓN · actividad paralizada"),
    }[tipo]


def saludo(tz, pt):
    h = datetime.now(tz).hour
    if pt:
        return "Bom dia" if 6 <= h < 13 else ("Boa tarde" if h < 20 else "Boa noite")
    return "Buenos días" if 6 <= h < 14 else ("Buenas tardes" if h < 21 else "Buenas noches")


def frase_intro(tipo, pt, fuente, varios):
    if pt:
        f = {"naranja": f"o {fuente} emitiu um <b>alerta laranja</b> que afeta",
             "cambio_naranja": f"o <b>alerta laranja</b> do {fuente} foi alterado (horário ou fenómeno) e afeta",
             "baja_naranja": f"o alerta do {fuente} <b>baixou de vermelho para laranja</b>. Mantêm-se as precauções em",
             "roja": f"o {fuente} emitiu um <b>alerta vermelho</b> que afeta",
             "cambio_roja": f"o <b>alerta vermelho</b> do {fuente} foi alterado (horário ou fenómeno) e afeta"}[tipo]
        return f"Informamos que {f} {'os seguintes centros' if varios else 'o seguinte centro'}:"
    f = {"naranja": f"{fuente} ha emitido una <b>alerta naranja</b> que afecta a",
         "cambio_naranja": f"la <b>alerta naranja</b> de {fuente} ha cambiado (horario o fenómeno) y afecta a",
         "baja_naranja": f"la alerta de {fuente} <b>ha bajado de roja a naranja</b>. Se mantienen las precauciones en",
         "roja": f"{fuente} ha emitido una <b>alerta roja</b> que afecta a",
         "cambio_roja": f"la <b>alerta roja</b> de {fuente} ha cambiado (horario o fenómeno) y afecta a"}[tipo]
    return f"Os informamos de que {f} {'los siguientes centros' if varios else 'este centro'}:"


def componer(tipo, items, pt, hora_pt=None):
    """items: [(centro, lista_avisos)] que comparten tipo y destinatarios."""
    titulo, estado = textos(tipo, pt)
    nombres = ", ".join(c["nombre"] for c, _ in items)
    asunto = f"[{titulo}] {nombres if len(nombres) < 90 else nombres[:87] + '…'}"
    hora_pt = pt if hora_pt is None else hora_pt
    tz = ZoneInfo("Europe/Lisbon" if hora_pt else "Europe/Madrid")
    lang = "pt" if pt else "es"
    col = {"amarillo": "#9A7400", "naranja": "#C25400", "rojo": "#C4122F"}
    color_estado = col["rojo" if "roja" in tipo else "naranja"]
    fuente = "IPMA" if hora_pt else "AEMET"
    nivel = 3 if "roja" in tipo else 2
    fens = [norm(a["fenomeno"]) for _, l in items for a in l if a["rank"] >= 2]
    calor = any(f in CALOR for f in fens)
    solo_calor = bool(fens) and all(f in CALOR for f in fens)
    if solo_calor:  # la guía de calor tiene sus propios estados
        estado = {(False, 2): "Calor · PREPARADOS", (False, 3): "Calor · ACTUACIÓN · zonas seguras",
                  (True, 2): "Calor · PREPARADOS", (True, 3): "Calor · ATUAÇÃO · zonas seguras"}[(pt, nivel)]
    t, h = [], []

    hola = saludo(tz, pt) + ","
    intro = frase_intro(tipo, pt, fuente, len(items) > 1)
    t += [hola, "", re.sub(r"</?b>", "", intro)]
    h.append(f"<p>{hola}</p><p>{intro}</p>")
    for c, lista in items:
        zona = (f"Distrito de {c['zona']} · IPMA" if c.get("pais") == "PT" else f"Zona AEMET: {c['zona']}")
        t.append(f"\n{c['nombre']} ({zona})\nEstado: {titulo} · {estado}")
        h.append(f"<h3 style='margin:16px 0 2px;color:#16324F'>{c['nombre']}</h3>"
                 f"<div style='color:#5A7088;font-size:13px'>{zona} · {c.get('municipio','')}</div>"
                 f"<div style='margin:6px 0;font-weight:bold;color:{color_estado}'>{titulo} · {estado}</div><ul>")
        for a in lista:
            if a["rank"] < 2:
                continue
            fen = FEN_PT.get(norm(a["fenomeno"]), a["fenomeno"]) if pt else a["fenomeno"]
            niv = NIV_PT.get(a["nivel"], a["nivel"]) if pt else a["nivel"]
            t.append(f"  - {fen} · {niv.upper()} · {fmt_hora(a['inicio'], tz, pt)} – {fmt_hora(a['fin'], tz, pt)}")
            h.append(f"<li><b style='color:{col.get(a['nivel'],'#16324F')}'>{niv.upper()}</b> {fen} · "
                     f"{fmt_hora(a['inicio'], tz, pt)} – {fmt_hora(a['fin'], tz, pt)}</li>")
        h.append("</ul>")

    # Qué hacer: medidas de la guía (lluvia/tormenta/viento/nieve y, si hay calor, las de calor)
    bloques = [] if solo_calor else [("L", nivel)]
    if calor:
        bloques.append(("C", nivel))
    tipos = list(dict.fromkeys(tipo_centro(c["nombre"]) for c, _ in items))
    cols = list(dict.fromkeys(k for tc in tipos for k in COLS[tc]))
    for tipo_g, n in bloques:
        if pt:
            cab = "O que fazer (calor)" if tipo_g == "C" else "O que fazer (chuva, trovoada, vento, neve)"
        else:
            cab = "Qué hacer (calor)" if tipo_g == "C" else "Qué hacer (lluvia, tormenta, viento, nieve)"
        caja = (f"<div style='margin-top:14px;padding:10px 14px;background:#FFF4EC;border-left:4px solid {color_estado};border-radius:6px'>"
                f"<b style='color:{color_estado}'>{cab}</b>")
        t += ["", cab + ":"]
        if n >= 3:  # alerta roja: medidas generales de la guía
            medidas = MEDIDAS[lang][(tipo_g, n)]
            t += ["  - " + m for m in medidas]
            caja += "<ul style='margin:6px 0 0;padding-left:18px'>" + "".join(f"<li>{m}</li>" for m in medidas) + "</ul>"
        else:  # alerta naranja: medidas por colectivo
            for k in cols:
                blk = MEDCOL[lang].get(k, {})
                if tipo_g not in blk:
                    continue
                tit = ALM[lang] if (k == "prod" and tipos == ["delegacion"]) else blk["t"]
                t += ["", "  " + tit] + ["  - " + m for m in blk[tipo_g]]
                caja += (f"<div style='margin-top:10px;font-weight:bold;font-size:12px;letter-spacing:.04em;color:{color_estado}'>{tit}</div>"
                         "<ul style='margin:4px 0 0;padding-left:18px'>" + "".join(f"<li>{m}</li>" for m in blk[tipo_g]) + "</ul>")
        h.append(caja + "</div>")

    if pt:
        pie1 = "Horas de Portugal. Mais informação e evolução do alerta no painel:"
        despedida = ["Cumprimentos,", "Aquasalud · PRL"]
    else:
        pie1 = ("Horas de Portugal." if hora_pt else "Horas peninsulares.") + " Más información y evolución de la alerta en el panel:"
        despedida = ["Un saludo,", "Aquasalud · PRL"]
    if pt:
        aviso = ("Este correio é enviado automaticamente pelo sistema de avisos meteorológicos da AQUASALUD. "
                 "Por favor, não responda a esta mensagem: esta caixa de correio não é consultada. "
                 "Para qualquer dúvida, contacte o seu técnico de PRL.")
    else:
        aviso = ("Este correo se envía automáticamente desde el sistema de avisos meteorológicos de AQUASALUD. "
                 "Por favor, no respondas a este mensaje: este buzón no se revisa. "
                 "Para cualquier duda, contacta con tu técnico de PRL.")
    t += ["", pie1, WEB, "", *despedida, "", "-----", aviso]
    h.append(f"<p style='font-size:13px;margin-top:16px'>{pie1} <a href='{WEB}'>{WEB}</a></p>"
             f"<p>{despedida[0]}<br><b>{despedida[1]}</b></p>"
             f"<p style='margin-top:18px;padding-top:8px;border-top:1px solid #D3E4EC;font-size:12px;color:#5A7088'>{aviso}</p>")
    html = (f"<html lang='{lang}'><head><meta charset='utf-8'></head>"
            f"<body><div lang='{lang}' style='font-family:Arial,sans-serif;font-size:14px;color:#16324F'>" + "".join(h) + "</div></body></html>")
    return asunto, "\n".join(t), html


# ---------------------------------------------------------------- envío
def enviar(para, cc, asunto, texto, html):
    remitente = (os.environ.get("MAIL_FROM") or os.environ.get("SMTP_USER") or "").strip()
    tenant, cid, csec = (os.environ.get(k, "").strip() for k in ("MS_TENANT_ID", "MS_CLIENT_ID", "MS_CLIENT_SECRET"))
    if tenant and cid and csec and remitente:
        tok = json.loads(urllib.request.urlopen(urllib.request.Request(
            f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
            data=urllib.parse.urlencode({"client_id": cid, "client_secret": csec, "grant_type": "client_credentials",
                                         "scope": "https://graph.microsoft.com/.default"}).encode()), timeout=30).read())["access_token"]
        body = {"message": {"subject": asunto, "body": {"contentType": "HTML", "content": html},
                            "toRecipients": [{"emailAddress": {"address": e}} for e in para],
                            "ccRecipients": [{"emailAddress": {"address": e}} for e in cc]},
                "saveToSentItems": True}
        urllib.request.urlopen(urllib.request.Request(
            f"https://graph.microsoft.com/v1.0/users/{urllib.parse.quote(remitente)}/sendMail",
            data=json.dumps(body).encode(), method="POST",
            headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"}), timeout=30).read()
        return "graph"
    user, pwd = os.environ.get("SMTP_USER", "").strip(), os.environ.get("SMTP_PASSWORD", "")
    if user and pwd:
        msg = EmailMessage()
        msg["Subject"], msg["From"] = asunto, formataddr((NOMBRE_REMITENTE, remitente))
        msg["Content-Language"] = "pt-PT" if re.search(r"lang='pt'", html) else "es-ES"
        msg["To"] = ", ".join(para)
        if cc:
            msg["Cc"] = ", ".join(cc)
        msg.set_content(texto)
        msg.add_alternative(html, subtype="html")
        host = os.environ.get("SMTP_HOST", "").strip() or (
            "smtp.gmail.com" if user.lower().endswith(("@gmail.com", "@googlemail.com")) else "smtp.office365.com")
        with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", "").strip() or "587"), timeout=30) as s:
            s.starttls(); s.ehlo()
            # Un solo método de acceso: con s.login() Gmail corta la conexión y se pierde el motivo del rechazo
            s.user, s.password = user, "".join(pwd.split())
            metodos = s.esmtp_features.get("auth", "").upper().split()
            try:
                if "LOGIN" in metodos:
                    s.auth("LOGIN", s.auth_login)
                else:
                    s.auth("PLAIN", s.auth_plain)
            except smtplib.SMTPAuthenticationError as e:
                motivo = e.smtp_error.decode("utf-8", "replace") if isinstance(e.smtp_error, bytes) else str(e.smtp_error)
                motivo = re.sub(r"\S*(?:https?://|@)\S*", "", motivo)  # el registro es público: sin enlaces ni correos
                raise RuntimeError(f"{host} rechaza el acceso: {e.smtp_code} {' '.join(motivo.split())[:200]}") from None
            s.send_message(msg)
        return "smtp"
    return None  # simulación


def prueba(centros, dest, ahora):
    """Envía a CORREO_PRUEBA un correo de ejemplo de ALERTA ROJA por cada técnico PRL (una delegación
    de cada uno). Ningún responsable recibe nada: arriba de cada correo se indica
    a quién iría en un aviso real."""
    a_quien = (os.environ.get("CORREO_PRUEBA") or os.environ.get("MAIL_FROM") or os.environ.get("SMTP_USER") or "").strip()
    modo, _, filtro = a_quien.lower().partition(":")  # p. ej. "responsables:bryan" -> solo la zona de Bryan
    filtro = filtro.strip()
    if modo == "cuatro":  # los cuatro ejemplos, solo a esas direcciones
        for m in ("naranja", "roja", "planta", "planta-roja"):
            os.environ["CORREO_PRUEBA"] = f"{m}:{filtro}"
            prueba(centros, dest, ahora)
        return
    a_tecnicos = modo == "tecnicos"        # alerta roja, cada ejemplo a su técnico PRL real
    a_responsables = modo == "responsables"  # alerta naranja, a los responsables reales con su PRL en copia
    real = a_tecnicos or a_responsables
    a_lista = modo in ("naranja", "roja", "planta", "planta-roja")  # "naranja:correo1,correo2" -> un ejemplo de alerta naranja solo a esas direcciones
    if modo in ("planta", "planta-roja"):  # "planta:correo1,correo2" -> igual, con un centro de producción de ejemplo
        centros = [c for c in centros if tipo_centro(c["nombre"]) == "planta"]
    lista = [e.strip() for e in (filtro if a_lista else a_quien).split(",") if e.strip()]
    if a_lista:
        filtro = ""
    elegidos, vistos = [], set()
    for c in centros:
        d = buscar_dest(dest, c["nombre"])
        if not d:
            continue
        clave = tuple(d["prl"])
        if filtro and not any(filtro in e for e in d["prl"]):
            continue
        if clave not in vistos:
            vistos.add(clave); elegidos.append(([c], d))
        elif filtro:  # prueba de una zona: hasta 3 delegaciones con los mismos destinatarios en un solo correo
            grupo, d0 = elegidos[-1]
            if len(grupo) < 3 and d == d0:
                grupo.append(c)
    if not elegidos:  # sin DESTINATARIOS: un único ejemplo
        elegidos = [([next(x for x in centros if x.get("pais", "ES") == "ES")], {"para": [], "prl": []})]
    if a_lista:
        elegidos = elegidos[:1]
    enviados = 0
    for i, (grupo, d) in enumerate(elegidos):
        c = grupo[0]
        en_pt = c.get("pais", "ES") == "PT"
        pt = en_pt and not "CENTRO PRODUCCI" in c["nombre"].upper()
        tipo = "naranja" if a_responsables or modo in ("naranja", "planta") else "roja"
        rank, niv = (3, "rojo") if tipo == "roja" else (2, "naranja")
        fens = ["Lluvias", "Tormentas", "Vientos"]
        items = [(x, [{"fenomeno": fens[j % 3], "nivel": niv, "rank": rank,
                       "inicio": (ahora + timedelta(hours=2 + j)).isoformat(),
                       "fin": (ahora + timedelta(hours=8 + j)).isoformat()}]) for j, x in enumerate(grupo)]
        asunto, texto, html = componer(tipo, items, pt, en_pt)
        if tipo == "roja":
            para, cc = d["prl"], []
        else:
            para = d["para"] or d["prl"]; cc = [e for e in d["prl"] if e not in para]
        if real:
            if not para:
                continue
            nivel_txt = "naranja" if a_responsables else "roja"
            nota = ("<div style='background:#EEF3F8;border:1px dashed #22579B;padding:8px 12px;margin-bottom:12px;font-size:13px'>"
                    "<b>CORREO DE PRUEBA - no es un aviso real.</b><br>Estamos probando el sistema automático de avisos "
                    f"meteorológicos de Aquasalud. Así recibirás los avisos de alerta {nivel_txt} de tus centros. No hay que hacer nada.</div>")
            destino = list(para)
        else:
            nota = ("<div style='background:#EEF3F8;border:1px dashed #22579B;padding:8px 12px;margin-bottom:12px;font-size:13px'>"
                    "<b>CORREO DE PRUEBA - no es un aviso real.</b><br>En un aviso real este correo iría a:<br>"
                    f"<b>Para:</b> {', '.join(para) or '—'}<br><b>CC:</b> {', '.join(cc) or '—'}</div>")
            destino = lista
        via = enviar(destino, list(cc) if real else [], "[PRUEBA] " + asunto,
                     f"CORREO DE PRUEBA - no es un aviso real\nPara: {', '.join(para)}\nCC: {', '.join(cc)}\n\n" + texto,
                     html.replace("<body>", "<body>" + nota, 1))
        if not via:
            log("Prueba: SIN CREDENCIALES, no se ha enviado")
            return
        enviados += 1
    log(f"Prueba: {enviados} correo(s) de ejemplo enviados " +
        ("a cada técnico PRL (alerta roja)" if a_tecnicos else
         "a los responsables con su PRL en copia (alerta naranja)" if a_responsables else "a CORREO_PRUEBA"))


# ---------------------------------------------------------------- principal
def main(avisos_path="avisos.json", index_path="index.html", estado_path="estado_correos.json"):
    ahora = datetime.now(timezone.utc)
    centros = cargar_centros(index_path)
    dest = cargar_destinatarios()
    data = json.load(open(avisos_path, encoding="utf-8"))

    if os.environ.get("PRUEBA", "").lower() in ("true", "1", "si", "sí"):
        prueba(centros, dest, ahora)
        return

    try:
        previo = json.load(open(estado_path, encoding="utf-8"))
    except Exception:
        previo = None
    estados = (previo or {}).get("centros", {})

    nuevo, envios = {}, {}
    for c in centros:
        en_pt = c.get("pais", "ES") == "PT"
        pt = en_pt and not "CENTRO PRODUCCI" in c["nombre"].upper()  # plantas: correo en español
        tz = ZoneInfo("Europe/Lisbon" if en_pt else "Europe/Madrid")
        hoy = ahora.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
        lista = avisos_centro(c, data.get("avisos", []), ahora, hoy + timedelta(days=2))
        nivel = max([a["rank"] for a in lista], default=0)
        f = firma(lista)
        nuevo[c["nombre"]] = {"nivel": nivel, "firma": f}
        ant = estados.get(c["nombre"], {"nivel": 0, "firma": []})
        tipo = None
        if nivel == 3:
            if ant["nivel"] < 3:
                tipo = "roja"
            elif ha_cambiado(f, ant["firma"], ahora):
                tipo = "cambio_roja"
        elif nivel == 2:
            if ant["nivel"] == 3:
                tipo = "baja_naranja"
            elif ant["nivel"] < 2:
                tipo = "naranja"
            elif ha_cambiado(f, ant["firma"], ahora):
                tipo = "cambio_naranja"
        if not tipo:
            continue
        d = buscar_dest(dest, c["nombre"])
        if not d:
            log(f"AVISO: {c['nombre']} -> {tipo}, pero no tiene destinatarios en DESTINATARIOS")
            continue
        if tipo in ("roja", "cambio_roja"):
            para, cc = d["prl"], []
        else:
            para = d["para"] or d["prl"]
            cc = [e for e in d["prl"] if e not in para]
        if not para:
            log(f"AVISO: {c['nombre']} -> {tipo}, sin direcciones válidas")
            continue
        clave = (tipo, pt, en_pt, tuple(para), tuple(cc))
        envios.setdefault(clave, []).append((c, lista))

    if previo is None:
        log("Primera ejecución: se guarda el estado actual sin enviar correos.")
        envios = {}

    fallos = 0
    for (tipo, pt, en_pt, para, cc), items in envios.items():
        asunto, texto, html = componer(tipo, items, pt, en_pt)
        nombres = ", ".join(c["nombre"] for c, _ in items)
        try:
            via = enviar(list(para), list(cc), asunto, texto, html)
            log(f"{'ENVIADO (' + via + ')' if via else 'SIMULACIÓN (sin credenciales)'}: {tipo} · {nombres} · "
                f"{len(para)} destinatario(s) + {len(cc)} en copia")
        except Exception as e:
            fallos += 1
            log(f"ERROR al enviar {tipo} · {nombres}: {type(e).__name__}: {str(e)[:300] if isinstance(e, RuntimeError) else ''}")
            for c, _ in items:  # no se marca como avisado: se reintenta en la siguiente ejecución
                nuevo[c["nombre"]] = estados.get(c["nombre"], {"nivel": 0, "firma": []})
    if not envios:
        log("Sin cambios de alerta naranja/roja que avisar.")

    json.dump({"actualizado": ahora.isoformat(timespec="seconds"), "centros": nuevo},
              open(estado_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if fallos:
        sys.exit(1)


if __name__ == "__main__":
    main(*sys.argv[1:])
