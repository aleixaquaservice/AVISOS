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
  0. Brevo (API):            BREVO_API_KEY, MAIL_FROM (remitente verificado en Brevo)
  1. Microsoft Graph (OAuth): MS_TENANT_ID, MS_CLIENT_ID, MS_CLIENT_SECRET, MAIL_FROM
  2. SMTP (Gmail u Outlook): SMTP_USER, SMTP_PASSWORD (contraseña de aplicación). El servidor se deduce del correo
     (@gmail.com -> smtp.gmail.com); opcional SMTP_HOST, SMTP_PORT, MAIL_FROM
  Sin credenciales funciona en modo simulación: registra qué se enviaría, sin enviar nada.

Prueba: PRUEBA=true envía un único correo de ejemplo a CORREO_PRUEBA (o a MAIL_FROM) y no toca el estado.
"""
import json, os, re, sys, smtplib, unicodedata, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr
from zoneinfo import ZoneInfo

WEB = "https://aleixaquaservice.github.io/AVISOS/"
RANK = {"amarillo": 1, "naranja": 2, "rojo": 3}
CUENTAN = {"lluvias", "tormentas", "vientos", "nevadas", "nieve", "lluvia", "viento", "tormenta", "nevada",
           "temperaturas maximas", "temperatura maxima", "altas temperaturas", "calor"}
FEN_PT = {"lluvias": "Precipitação", "tormentas": "Trovoada", "vientos": "Vento", "nevadas": "Neve",
          "temperaturas maximas": "Tempo quente"}
NIV_PT = {"amarillo": "amarelo", "naranja": "laranja", "rojo": "vermelho"}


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
            "naranja": ("ALERTA LARANJA", "PREPARADOS · teletrabalho e precauções"),
            "cambio_naranja": ("ALTERAÇÃO NO ALERTA LARANJA", "PREPARADOS · teletrabalho e precauções"),
            "baja_naranja": ("PASSA DE VERMELHO A LARANJA", "PREPARADOS · teletrabalho e precauções"),
            "roja": ("ALERTA VERMELHO", "PARALISAÇÃO · não se faz a distribuição"),
            "cambio_roja": ("ALTERAÇÃO NO ALERTA VERMELHO", "PARALISAÇÃO · não se faz a distribuição"),
        }[tipo]
    return {
        "naranja": ("ALERTA NARANJA", "PREPARADOS · teletrabajo y precauciones"),
        "cambio_naranja": ("CAMBIO EN LA ALERTA NARANJA", "PREPARADOS · teletrabajo y precauciones"),
        "baja_naranja": ("BAJA DE ROJA A NARANJA", "PREPARADOS · teletrabajo y precauciones"),
        "roja": ("ALERTA ROJA", "PARALIZACIÓN · no se reparte"),
        "cambio_roja": ("CAMBIO EN LA ALERTA ROJA", "PARALIZACIÓN · no se reparte"),
    }[tipo]


def componer(tipo, items, pt, hora_pt=None):
    """items: [(centro, lista_avisos)] que comparten tipo y destinatarios."""
    titulo, estado = textos(tipo, pt)
    nombres = ", ".join(c["nombre"] for c, _ in items)
    asunto = f"[{titulo}] {nombres if len(nombres) < 90 else nombres[:87] + '…'}"
    hora_pt = pt if hora_pt is None else hora_pt
    tz = ZoneInfo("Europe/Lisbon" if hora_pt else "Europe/Madrid")
    col = {"amarillo": "#9A7400", "naranja": "#C25400", "rojo": "#C4122F"}
    t, h = [], []
    intro = ("Aviso automático do painel de alertas IPMA da Aquasalud." if pt
             else "Aviso automático del panel de avisos meteorológicos de Aquasalud (AEMET / IPMA).")
    t.append(intro); h.append(f"<p style='color:#5A7088;font-size:13px'>{intro}</p>")
    for c, lista in items:
        zona = (f"Distrito de {c['zona']} (IPMA)" if c.get("pais") == "PT" else f"Zona AEMET: {c['zona']}")
        t.append(f"\n{c['nombre']} ({zona})\nEstado: {titulo} · {estado}")
        h.append(f"<h3 style='margin:16px 0 2px;color:#16324F'>{c['nombre']}</h3>"
                 f"<div style='color:#5A7088;font-size:13px'>{zona} · {c.get('municipio','')}</div>"
                 f"<div style='margin:6px 0;font-weight:bold;color:{col['rojo' if 'roja' in tipo else 'naranja']}'>{titulo} · {estado}</div><ul>")
        for a in lista:
            if a["rank"] < 2:
                continue
            fen = FEN_PT.get(norm(a["fenomeno"]), a["fenomeno"]) if pt else a["fenomeno"]
            niv = NIV_PT.get(a["nivel"], a["nivel"]) if pt else a["nivel"]
            linea = f"{fen} · {niv.upper()} · {fmt_hora(a['inicio'], tz, pt)} – {fmt_hora(a['fin'], tz, pt)}"
            t.append("  - " + linea)
            h.append(f"<li><b style='color:{col.get(a['nivel'],'#16324F')}'>{niv.upper()}</b> {fen} · "
                     f"{fmt_hora(a['inicio'], tz, pt)} – {fmt_hora(a['fin'], tz, pt)}</li>")
        h.append("</ul>")
    pie = ("Horas de Portugal. Consulte o painel: " if pt else ("Horas de Portugal. " if hora_pt else "Horas peninsulares. ") + "Consulta el panel: ") + WEB
    t.append("\n" + pie)
    h.append(f"<p style='font-size:13px'>{pie.replace(WEB, f'<a href=\"{WEB}\">{WEB}</a>')}</p>")
    return asunto, "\n".join(t), "<div style='font-family:Arial,sans-serif'>" + "".join(h) + "</div>"


# ---------------------------------------------------------------- envío
def enviar(para, cc, asunto, texto, html):
    remitente = (os.environ.get("MAIL_FROM") or os.environ.get("SMTP_USER") or "").strip()
    brevo = os.environ.get("BREVO_API_KEY", "").strip()
    if brevo and remitente:
        body = {"sender": {"name": "Avisos meteorológicos Aquasalud", "email": remitente},
                "to": [{"email": e} for e in para], "subject": asunto, "htmlContent": html, "textContent": texto}
        if cc:
            body["cc"] = [{"email": e} for e in cc]
        req = urllib.request.Request("https://api.brevo.com/v3/smtp/email", data=json.dumps(body).encode(), method="POST",
                                     headers={"api-key": brevo, "Content-Type": "application/json", "Accept": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=30).read()
        except urllib.error.HTTPError as e:  # mensaje de Brevo sin datos personales (no incluye destinatarios)
            msg = re.sub(r"[\w.+-]+@[\w.-]+", "***", e.read().decode("utf-8", "replace"))[:300]
            raise RuntimeError(f"Brevo {e.code}: {msg}") from None
        return "brevo"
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
        msg["Subject"], msg["From"] = asunto, formataddr(("Avisos meteorológicos Aquasalud", remitente))
        msg["To"] = ", ".join(para)
        if cc:
            msg["Cc"] = ", ".join(cc)
        msg.set_content(texto)
        msg.add_alternative(html, subtype="html")
        host = os.environ.get("SMTP_HOST", "").strip() or (
            "smtp.gmail.com" if user.lower().endswith(("@gmail.com", "@googlemail.com")) else "smtp.office365.com")
        with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", "").strip() or "587"), timeout=30) as s:
            s.starttls(); s.login(user, pwd.replace(" ", "")); s.send_message(msg)
        return "smtp"
    return None  # simulación


def mantener_brevo(previo, ahora):
    """Las claves de Brevo caducan tras 90 días sin uso: una consulta semanal (sin enviar nada) la mantiene activa."""
    clave = os.environ.get("BREVO_API_KEY", "").strip()
    ultimo = (previo or {}).get("brevo_ping")
    if not clave:
        return ultimo
    if ultimo and ahora - datetime.fromisoformat(ultimo) < timedelta(days=7):
        return ultimo
    try:
        urllib.request.urlopen(urllib.request.Request(
            "https://api.brevo.com/v3/smtp/statistics/aggregatedReport?days=1",
            headers={"api-key": clave, "Accept": "application/json"}), timeout=30).read()
        log("Brevo: clave comprobada y activa.")
        return ahora.isoformat(timespec="seconds")
    except Exception as e:
        log(f"AVISO Brevo: no se ha podido comprobar la clave ({getattr(e, 'code', type(e).__name__)}).")
        return ultimo


# ---------------------------------------------------------------- principal
def main(avisos_path="avisos.json", index_path="index.html", estado_path="estado_correos.json"):
    ahora = datetime.now(timezone.utc)
    centros = cargar_centros(index_path)
    dest = cargar_destinatarios()
    data = json.load(open(avisos_path, encoding="utf-8"))

    if os.environ.get("PRUEBA", "").lower() in ("true", "1", "si", "sí"):
        a_quien = (os.environ.get("CORREO_PRUEBA") or os.environ.get("MAIL_FROM") or os.environ.get("SMTP_USER") or "").strip()
        c = next(x for x in centros if x.get("pais", "ES") == "ES")
        falso = [{"fenomeno": "Lluvias", "nivel": "naranja", "rank": 2,
                  "inicio": (ahora + timedelta(hours=2)).isoformat(), "fin": (ahora + timedelta(hours=8)).isoformat()}]
        asunto, texto, html = componer("naranja", [(c, falso)], False)
        via = enviar([a_quien], [], "[PRUEBA] " + asunto, "CORREO DE PRUEBA - no es un aviso real\n\n" + texto,
                     "<p><b>CORREO DE PRUEBA - no es un aviso real</b></p>" + html)
        log(f"Prueba: {'enviada por ' + via if via else 'SIN CREDENCIALES, no se ha enviado'}")
        return

    try:
        previo = json.load(open(estado_path, encoding="utf-8"))
    except Exception:
        previo = None
    estados = (previo or {}).get("centros", {})

    nuevo, envios = {}, {}
    for c in centros:
        en_pt = c.get("pais", "ES") == "PT"
        pt = en_pt and not c["nombre"].upper().startswith("CENTRO PRODUCCI")  # plantas: correo en español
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
        d = dest.get(norm(c["nombre"]))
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

    ping = mantener_brevo(previo, ahora)
    json.dump({"actualizado": ahora.isoformat(timespec="seconds"), "brevo_ping": ping, "centros": nuevo},
              open(estado_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if fallos:
        sys.exit(1)


if __name__ == "__main__":
    main(*sys.argv[1:])
