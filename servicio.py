"""Servicio local de Odonto Ramírez.

Corre la app en segundo plano, la vuelve a levantar si se cae y busca
actualizaciones en GitHub. Normalmente lo usás a través de odonto.bat.

Uso:
    python servicio.py iniciar [--abrir]   arranca en segundo plano
    python servicio.py detener
    python servicio.py reiniciar
    python servicio.py actualizar          busca en GitHub y aplica los cambios
    python servicio.py volver              vuelve a la versión anterior a la última actualización
    python servicio.py consola             corre la app en la ventana, para ver errores
    python servicio.py estado [--breve]
    python servicio.py abrir               abre la app en el navegador
    python servicio.py log                 muestra el registro
    python servicio.py autoinicio          activa/desactiva el inicio con Windows
    python servicio.py red                 revisa y configura el acceso desde otros equipos
    python servicio.py accesos             crea accesos directos en el escritorio y el menú Inicio
    python servicio.py clave USUARIO       contraseña provisoria para quien no puede entrar
    python servicio.py configurar          crea odonto.env y la clave secreta
    python servicio.py supervisar          (interno) proceso que queda en segundo plano
"""
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
INST = RAIZ / "instance"
CONTROL = INST / "control"
ESTADO = INST / "estado.json"
PIDF = INST / "servicio.pid"
LOGS = INST / "logs"
LOG = LOGS / "servicio.log"
LOG_SERVIDOR = LOGS / "servidor.log"
RESPALDOS = INST / "respaldos"
ENV_FILE = RAIZ / "odonto.env"
ENV_EJEMPLO = RAIZ / "odonto.env.ejemplo"

ES_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
SIN_VENTANA = CREATE_NO_WINDOW if ES_WINDOWS else 0

DEFAULTS = {
    "PUERTO": "5050",
    "RED": "0",                 # 1 = también desde el celular u otra PC, siempre por https
    "PUERTO_RED": "5443",
    "RESPALDO_EXTRA": "",       # carpeta adicional para las copias (pendrive, OneDrive, Google Drive…)
    "AUTO_ACTUALIZAR": "1",
    "INTERVALO_MINUTOS": "30",
    "RAMA": "main",
    "REPOSITORIO": "CamiloJRamirezC/OdontoRamirez",
    "GITHUB_TOKEN": "",
}
LATIDO_MAX = 30          # segundos sin latido = servicio colgado o apagado
MAX_CAIDAS = 5           # caídas seguidas en 5 minutos antes de rendirse


# ------------------------------------------------------------------ utilidades

def ahora():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(msg):
    LOGS.mkdir(parents=True, exist_ok=True)
    try:
        if LOG.exists() and LOG.stat().st_size > 1_000_000:
            LOG.replace(LOG.with_suffix(".log.1"))
        with LOG.open("a", encoding="utf-8") as f:
            f.write(f"[{ahora()}] {msg}\n")
    except OSError:
        pass


def decir(msg=""):
    """print() que no falla con pythonw (sin consola)."""
    if sys.stdout is not None:
        try:
            print(msg, flush=True)
        except (OSError, UnicodeEncodeError):
            pass


def leer_config():
    cfg = dict(DEFAULTS)
    if ENV_FILE.exists():
        for linea in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            linea = linea.strip()
            if not linea or linea.startswith("#") or "=" not in linea:
                continue
            clave, valor = linea.split("=", 1)
            cfg[clave.strip().upper()] = valor.strip().strip('"').strip("'")
    return cfg


def url_app(cfg=None):
    cfg = cfg or leer_config()
    return f"http://127.0.0.1:{cfg['PUERTO']}"


def en_red(cfg):
    return cfg["RED"] == "1"


def ip_local():
    """IP de esta PC en la red (no envía datos: solo elige la interfaz de salida)."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return ""
    finally:
        s.close()


def url_red(cfg=None):
    cfg = cfg or leer_config()
    ip = ip_local() if en_red(cfg) else ""
    return f"https://{ip}:{cfg['PUERTO_RED']}" if ip else ""


def guardar_en_env(clave, valor):
    """Cambia (o agrega) una línea CLAVE=valor en odonto.env sin tocar el resto."""
    if not ENV_FILE.exists():
        cmd_configurar()
    lineas = ENV_FILE.read_text(encoding="utf-8-sig").splitlines() if ENV_FILE.exists() else []
    nueva, hecho = f"{clave}={valor}", False
    for i, linea in enumerate(lineas):
        if linea.strip().split("=", 1)[0].strip().upper() == clave and not linea.strip().startswith("#"):
            lineas[i], hecho = nueva, True
    if not hecho:
        lineas.append(nueva)
    ENV_FILE.write_text("\n".join(lineas) + "\n", encoding="utf-8")


_MARCA_APP = "--app-id".encode("utf-16-le")


def buscar_app_instalada():
    """Acceso directo que crean Chrome o Edge al instalar Odonto Ramírez como app (desde el navegador)."""
    if not ES_WINDOWS or not os.environ.get("APPDATA"):
        return None
    programas = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    if not programas.exists():
        return None
    inicio = programas / "Startup"
    for ruta in programas.rglob("*.lnk"):
        if inicio in ruta.parents or not ruta.stem.lower().startswith("odonto"):
            continue
        try:
            if _MARCA_APP in ruta.read_bytes():   # nuestros propios accesos directos no lo tienen
                return ruta
        except OSError:
            continue
    return None


def abrir_app(url=None):
    """Abre la ventana de la app instalada; si no está instalada, el navegador."""
    url = url or url_app()
    acceso = buscar_app_instalada()
    if acceso:
        try:
            os.startfile(str(acceso))
            return
        except OSError as e:
            log(f"No se pudo abrir la app instalada ({e}); se usa el navegador")
    webbrowser.open(url)


def clave_secreta():
    archivo = INST / "secret_key"
    if not archivo.exists():
        INST.mkdir(parents=True, exist_ok=True)
        archivo.write_text(secrets.token_hex(32), encoding="utf-8")
    return archivo.read_text(encoding="utf-8").strip()


def python_consola():
    """python.exe (aunque el servicio corra con pythonw.exe)."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        candidato = exe.with_name("python.exe")
        if candidato.exists():
            return str(candidato)
    return str(exe)


def python_sin_ventana():
    exe = Path(sys.executable)
    if ES_WINDOWS:
        candidato = exe.with_name("pythonw.exe")
        if candidato.exists():
            return str(candidato)
    return str(exe)


def leer_estado():
    try:
        return json.loads(ESTADO.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def escribir_estado(estado):
    """Escritura atómica. En Windows el reemplazo falla si la app está leyendo el
    archivo en ese instante: se reintenta y, si no se puede, se deja para el próximo latido."""
    INST.mkdir(parents=True, exist_ok=True)
    tmp = ESTADO.with_suffix(".tmp")
    for _ in range(5):
        try:
            tmp.write_text(json.dumps(estado, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, ESTADO)
            return True
        except OSError:
            time.sleep(0.1)
    return False


def pid_vivo(pid):
    if not pid:
        return False
    if ES_WINDOWS:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        codigo = ctypes.c_ulong()
        k32.GetExitCodeProcess(h, ctypes.byref(codigo))
        k32.CloseHandle(h)
        return codigo.value == 259  # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError):
        return False
    try:  # un proceso zombi ya terminó aunque todavía exista
        estado = Path(f"/proc/{int(pid)}/stat").read_text().split(")")[-1].split()[0]
        return estado != "Z"
    except OSError:
        return True


def matar_pid(pid):
    if ES_WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                       creationflags=SIN_VENTANA)
    else:
        import signal
        try:
            os.killpg(int(pid), signal.SIGTERM)
        except OSError:
            try:
                os.kill(int(pid), signal.SIGTERM)
            except OSError:
                pass


def servicio_corriendo():
    try:
        pid = int(PIDF.read_text().strip())
    except (OSError, ValueError):
        return False, None
    estado = leer_estado()
    latido = estado.get("latido_ts", 0)
    return pid_vivo(pid) and time.time() - latido < LATIDO_MAX, pid


def app_responde(cfg=None, timeout=3):
    try:
        with urllib.request.urlopen(url_app(cfg) + "/salud", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def enviar_orden(accion):
    CONTROL.mkdir(parents=True, exist_ok=True)
    (CONTROL / accion).write_text(ahora(), encoding="utf-8")


# ------------------------------------------------------------------ actualizaciones (sin git)

VERSION = INST / "version.json"   # qué versión de GitHub está instalada


def leer_version():
    try:
        return json.loads(VERSION.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def guardar_version(sha, mensaje="", fecha_iso=""):
    INST.mkdir(parents=True, exist_ok=True)
    VERSION.write_text(json.dumps({"sha": sha, "mensaje": mensaje, "fecha": _fecha_local(fecha_iso),
                                   "instalado": ahora()}, ensure_ascii=False, indent=1), encoding="utf-8")


def _fecha_local(iso):
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except (ValueError, AttributeError):
        return ""


def version_actual():
    v = leer_version()
    if not v.get("sha"):
        return {"commit": "", "fecha": "", "mensaje": "Se identifica en la próxima revisión de GitHub"}
    return {"commit": v["sha"][:7], "fecha": v.get("fecha", ""), "mensaje": v.get("mensaje", "")}


def modo_actualizacion():
    return "github"   # siempre igual: descarga directa, con o sin git instalado


def respaldar_bd():
    """Copia rápida antes de actualizar. Usa la copia en caliente de SQLite: es segura con la app abierta."""
    import sqlite3
    bd = INST / "odonto.db"
    if not bd.exists():
        return None
    RESPALDOS.mkdir(parents=True, exist_ok=True)
    destino = RESPALDOS / f"antes-de-actualizar-{datetime.now():%Y%m%d-%H%M%S}.db"
    try:
        origen, copia = sqlite3.connect(bd), sqlite3.connect(destino)
        with copia:
            origen.backup(copia)
        origen.close()
        copia.close()
    except sqlite3.Error as e:
        raise RuntimeError(f"no se pudo respaldar la base antes de actualizar: {e}") from e
    for viejo in sorted(RESPALDOS.glob("antes-de-actualizar-*.db"))[:-10]:
        viejo.unlink(missing_ok=True)
    return destino


INACTIVIDAD_MIN = 10   # minutos sin uso para poder aplicar una actualización automática


def en_uso():
    """True si alguien usó la app hace poco: no se la reinicia en medio de una consulta."""
    try:
        return time.time() - (INST / "ultima_actividad").stat().st_mtime < INACTIVIDAD_MIN * 60
    except OSError:
        return False


def instalar_dependencias():
    code = subprocess.run(
        [python_consola(), "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r",
         str(RAIZ / "requirements.txt")],
        cwd=RAIZ, capture_output=True, text=True, creationflags=SIN_VENTANA)
    if code.returncode:
        log("Error instalando dependencias: " + (code.stderr or "")[-800:])
    return code.returncode == 0


def puede_volver():
    import actualizador
    return bool(actualizador.list_backups(INST))


def _novedades(commits):
    return [{"sha": c["sha"], "mensaje": c["message"], "fecha": _fecha_local(c.get("date") or "")} for c in commits][:15]


def revisar(aplicar, cfg):
    """Compara los archivos con GitHub y, si aplicar=True, baja los que cambiaron."""
    import actualizador
    res = {"ultima_revision": ahora(), "pendientes": 0, "cambios": [], "aplicada": False,
           "modo_actualizacion": "github", "novedades": []}
    repo, rama, token = cfg["REPOSITORIO"], cfg["RAMA"], cfg.get("GITHUB_TOKEN") or None
    instalado = leer_version().get("sha")
    try:
        if not aplicar:
            st = actualizador.status(RAIZ, repo, rama, token, instalado)
            if st["upToDate"]:
                if instalado != st["latest"]["sha"]:   # los archivos ya son esa versión
                    guardar_version(st["latest"]["sha"], st["latest"]["message"], st["latest"]["date"] or "")
                return {**res, "actualizacion": "al_dia", "mensaje_actualizacion": "Al día con GitHub"}
            return {**res, "actualizacion": "disponible", "pendientes": len(st["changed"]),
                    "novedades": _novedades(st["commits"]),
                    "mensaje_actualizacion": f"Hay una versión nueva en GitHub ({len(st['changed'])} archivo(s))"}
        respaldo = None
        st = actualizador.status(RAIZ, repo, rama, token, instalado)
        if not st["upToDate"]:
            respaldo = respaldar_bd()
        r = actualizador.apply(RAIZ, INST, repo, rama, token, instalado)
    except actualizador.UpdateError as e:
        log(f"Actualización: {e}")
        return {**res, "actualizacion": "error", "mensaje_actualizacion": str(e)}
    except Exception as e:
        log(f"Actualización falló: {e!r}")
        return {**res, "actualizacion": "error", "mensaje_actualizacion": "No se pudo actualizar (mirá el registro)"}
    guardar_version(r["sha"], r.get("message", ""), r.get("date") or "")
    if not r["updated"]:
        return {**res, "actualizacion": "al_dia", "mensaje_actualizacion": "Al día con GitHub"}
    if r["requirementsChanged"]:
        instalar_dependencias()
    log(f"Actualizado a {r['sha'][:7]} ({len(r['updated'])} archivo(s): {', '.join(r['updated'][:12])}); "
        f"copia del programa: {r['backup']}; respaldo de datos: {respaldo}")
    return {**res, "actualizacion": "aplicada", "cambios": r["updated"], "aplicada": True,
            "pendientes": len(r["updated"]), "novedades": _novedades(st.get("commits", [])),
            "mensaje_actualizacion": f"Actualizado: {len(r['updated'])} archivo(s) nuevo(s)"}


def volver_version_anterior():
    """Restaura la última copia del programa guardada antes de una actualización."""
    import actualizador
    try:
        r = actualizador.rollback(RAIZ, INST)
    except actualizador.UpdateError as e:
        return {"actualizacion": "error", "mensaje_actualizacion": str(e), "ultima_revision": ahora(),
                "aplicada": False, "cambios": []}
    if r.get("sha"):
        guardar_version(r["sha"], "Versión anterior restaurada")
    else:
        VERSION.unlink(missing_ok=True)
    if r["requirementsChanged"]:
        instalar_dependencias()
    log(f"Vuelta a la versión anterior ({len(r['restored'])} archivo(s))")
    return {"actualizacion": "restaurada", "ultima_revision": ahora(), "aplicada": True, "cambios": r["restored"],
            "mensaje_actualizacion": f"Se volvió a la versión anterior ({len(r['restored'])} archivo(s))"}


# ------------------------------------------------------------------ supervisor

def lanzar_supervisor():
    kw = dict(cwd=RAIZ, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
              stderr=subprocess.DEVNULL, close_fds=True)
    args = [python_sin_ventana(), str(RAIZ / "servicio.py"), "supervisar"]
    if ES_WINDOWS:
        base = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen(args, creationflags=base | CREATE_BREAKAWAY_FROM_JOB, **kw)
        except OSError:
            subprocess.Popen(args, creationflags=base, **kw)
    else:
        subprocess.Popen(args, start_new_session=True, **kw)


def entorno_app(cfg):
    """Variables que recibe servidor.py."""
    return {"PORT": cfg["PUERTO"], "RED": cfg["RED"], "PUERTO_RED": cfg["PUERTO_RED"],
            "RESPALDO_EXTRA": cfg["RESPALDO_EXTRA"], "SECRET_KEY": clave_secreta(), "PYTHONUNBUFFERED": "1"}


class Supervisor:
    def __init__(self):
        self.hijo = None
        self.log_hijo = None
        self.caidas = []
        self.estado = {}
        self.ultimo_guardado = 0

    def guardar(self, forzar=False, **cambios):
        self.estado.update(cambios)
        if forzar or cambios or time.time() - self.ultimo_guardado > 3:
            self.estado["latido"] = ahora()
            self.estado["latido_ts"] = time.time()
            escribir_estado(self.estado)
            self.ultimo_guardado = time.time()

    def lanzar_app(self):
        cfg = leer_config()
        LOGS.mkdir(parents=True, exist_ok=True)
        if LOG_SERVIDOR.exists() and LOG_SERVIDOR.stat().st_size > 2_000_000:
            LOG_SERVIDOR.replace(LOG_SERVIDOR.with_suffix(".log.1"))
        env = os.environ.copy()
        env.update({
            **entorno_app(cfg), "ODONTO_CONTROL": str(CONTROL), "ODONTO_ESTADO": str(ESTADO),
            "PYTHONIOENCODING": "utf-8",
        })
        self.log_hijo = LOG_SERVIDOR.open("a", encoding="utf-8")
        self.log_hijo.write(f"\n===== {ahora()} inicio del servidor =====\n")
        self.log_hijo.flush()
        self.hijo = subprocess.Popen([python_consola(), str(RAIZ / "servidor.py")], cwd=RAIZ, env=env,
                                     stdout=self.log_hijo, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL, creationflags=SIN_VENTANA)
        log(f"Servidor iniciado (pid {self.hijo.pid}) en {url_app(cfg)}")
        self.guardar(forzar=True, servidor="corriendo", servidor_pid=self.hijo.pid,
                     servidor_iniciado=ahora(), url=url_app(cfg),
                     url_red=url_red(cfg), modo_actualizacion=modo_actualizacion(),
                     version=version_actual(), mensaje="")

    def parar_app(self):
        if self.hijo and self.hijo.poll() is None:
            self.hijo.terminate()
            try:
                self.hijo.wait(10)
            except subprocess.TimeoutExpired:
                self.hijo.kill()
                self.hijo.wait(5)
        self.hijo = None
        if self.log_hijo:
            self.log_hijo.close()
            self.log_hijo = None

    def reiniciar_app(self, motivo):
        log(f"Reiniciando servidor: {motivo}")
        self.guardar(forzar=True, servidor="reiniciando")
        self.parar_app()
        self.caidas.clear()
        self.lanzar_app()

    def procesar_revision(self, res):
        self.guardar(forzar=True, puede_volver=puede_volver(), **{k: v for k, v in res.items() if k != "aplicada"})
        if not res.get("aplicada"):
            return "seguir"
        # Con archivos nuevos se relanza todo (servicio y web) para que no quede código viejo en memoria
        log("Archivos nuevos: se relanza el servicio completo")
        return "relanzar"

    def correr(self):
        INST.mkdir(parents=True, exist_ok=True)
        CONTROL.mkdir(parents=True, exist_ok=True)
        for orden in CONTROL.iterdir():
            try:
                orden.unlink(missing_ok=True)
            except OSError:
                pass
        PIDF.write_text(str(os.getpid()))
        cfg = leer_config()
        log(f"Servicio iniciado (pid {os.getpid()})")
        anterior = leer_estado()
        self.estado = {
            "pid": os.getpid(), "iniciado": ahora(),
            "auto_actualizar": cfg["AUTO_ACTUALIZAR"] == "1",
            "intervalo_minutos": int(cfg["INTERVALO_MINUTOS"] or 30),
            "modo_actualizacion": modo_actualizacion(),
            "puede_volver": puede_volver(),
            # No se arrastra el mensaje anterior (puede venir de una versión vieja del servicio),
            # salvo el aviso de una actualización recién aplicada, para que se vea
            "ultima_revision": anterior.get("ultima_revision", ""),
            "actualizacion": "pendiente",
            "mensaje_actualizacion": "Se revisa GitHub en unos segundos…",
            "novedades": [],
        }
        if anterior.get("actualizacion") in ("aplicada", "restaurada"):
            for clave in ("actualizacion", "mensaje_actualizacion", "novedades", "cambios"):
                if clave in anterior:
                    self.estado[clave] = anterior[clave]
        # Si alguien reemplaza servicio.py en disco (actualización manual), el servicio se relanza solo
        archivo_servicio = RAIZ / "servicio.py"
        firma_servicio = archivo_servicio.stat().st_mtime if archivo_servicio.exists() else 0
        proxima_revision = time.time() + 8
        salida = "detener"
        try:
            self.lanzar_app()
            while True:
                ordenes = set()
                for archivo in CONTROL.iterdir():
                    try:
                        archivo.unlink(missing_ok=True)
                        ordenes.add(archivo.name)
                    except OSError:
                        pass  # la app todavía lo está escribiendo; se toma en la próxima vuelta

                if "detener" in ordenes:
                    log("Orden recibida: detener")
                    break
                if "actualizar" in ordenes:
                    log("Orden recibida: buscar y aplicar actualizaciones")
                    self.guardar(forzar=True, actualizacion="buscando",
                                 mensaje_actualizacion="Buscando actualizaciones…")
                    if self.procesar_revision(revisar(True, leer_config())) == "relanzar":
                        salida = "relanzar"
                        break
                    proxima_revision = time.time() + int(cfg["INTERVALO_MINUTOS"] or 30) * 60
                elif "volver" in ordenes:
                    log("Orden recibida: volver a la versión anterior")
                    self.guardar(forzar=True, actualizacion="buscando",
                                 mensaje_actualizacion="Volviendo a la versión anterior…")
                    if self.procesar_revision(volver_version_anterior()) == "relanzar":
                        salida = "relanzar"
                        break
                elif "reiniciar" in ordenes:
                    # Se relanza el servicio completo (no solo la web) para cargar cualquier código nuevo
                    log("Orden recibida: reiniciar (servicio completo)")
                    salida = "relanzar"
                    break

                try:
                    if archivo_servicio.stat().st_mtime != firma_servicio:
                        log("servicio.py cambió en disco: se relanza el servicio con el código nuevo")
                        salida = "relanzar"
                        break
                except OSError:
                    pass

                if self.hijo is not None and self.hijo.poll() is not None:
                    codigo = self.hijo.returncode
                    self.parar_app()
                    self.caidas = [t for t in self.caidas if time.time() - t < 300] + [time.time()]
                    if len(self.caidas) >= MAX_CAIDAS:
                        log(f"El servidor se cayó {MAX_CAIDAS} veces seguidas; queda detenido. Ver servidor.log")
                        self.guardar(forzar=True, servidor="error",
                                     mensaje="El servidor no logra arrancar. Revisá el registro y reiniciá.")
                    else:
                        log(f"El servidor se cerró (código {codigo}); se vuelve a iniciar")
                        time.sleep(2)
                        self.lanzar_app()

                if time.time() >= proxima_revision:
                    cfg = leer_config()
                    aplicar = cfg["AUTO_ACTUALIZAR"] == "1" and not en_uso()
                    if self.procesar_revision(revisar(aplicar, cfg)) == "relanzar":
                        salida = "relanzar"
                        break
                    proxima_revision = time.time() + int(cfg["INTERVALO_MINUTOS"] or 30) * 60

                self.guardar()
                time.sleep(1)
        except Exception as e:  # que quede registrado cualquier error inesperado
            log(f"Error inesperado en el servicio: {e!r}")
            raise
        finally:
            self.parar_app()
            if salida == "relanzar":
                lanzar_supervisor()
            else:
                self.guardar(forzar=True, servidor="detenido")
                log("Servicio detenido")
                try:
                    if PIDF.read_text().strip() == str(os.getpid()):
                        PIDF.unlink()
                except OSError:
                    pass


# ------------------------------------------------------------------ comandos

def esperar(condicion, segundos, puntos=True):
    fin = time.time() + segundos
    while time.time() < fin:
        if condicion():
            if puntos:
                decir("")
            return True
        if puntos and sys.stdout is not None:
            sys.stdout.write(".")
            sys.stdout.flush()
        time.sleep(1)
    if puntos:
        decir("")
    return False


def cmd_configurar():
    INST.mkdir(parents=True, exist_ok=True)
    if not ENV_FILE.exists() and ENV_EJEMPLO.exists():
        shutil.copy(ENV_EJEMPLO, ENV_FILE)
        decir("Se creó odonto.env con la configuración por defecto.")
    clave_secreta()
    return 0


def cmd_iniciar(abrir=False):
    cmd_configurar()
    cfg = leer_config()
    corriendo, _ = servicio_corriendo()
    if corriendo:
        decir(f"Odonto Ramírez ya está corriendo en {url_app(cfg)}")
    else:
        if app_responde(cfg, timeout=2):
            decir(f"El puerto {cfg['PUERTO']} ya está ocupado por otra copia de la app o por otro programa.")
            decir("Detenela primero o cambiá PUERTO en odonto.env.")
            return 1
        decir("Iniciando Odonto Ramírez en segundo plano", )
        lanzar_supervisor()
        if not esperar(lambda: app_responde(cfg, 2), 45):
            decir("No respondió a tiempo. Últimas líneas del registro:")
            mostrar_log(15)
            return 1
        decir(f"Listo: {url_app(cfg)}")
    if abrir:
        abrir_app(url_app(cfg))
    return 0


def cmd_detener():
    corriendo, pid = servicio_corriendo()
    if not corriendo and not (pid and pid_vivo(pid)):
        decir("Odonto Ramírez no está corriendo.")
        return 0
    decir("Deteniendo Odonto Ramírez")
    enviar_orden("detener")
    if not esperar(lambda: not pid_vivo(pid), 20):
        decir("No se detuvo solo; se fuerza el cierre.")
        estado = leer_estado()
        if estado.get("servidor_pid"):
            matar_pid(estado["servidor_pid"])
        matar_pid(pid)
        PIDF.unlink(missing_ok=True)
    decir("Detenido.")
    return 0


def cmd_reiniciar():
    corriendo, _ = servicio_corriendo()
    if not corriendo:
        return cmd_iniciar()
    cfg = leer_config()
    previo = leer_estado().get("servidor_iniciado")
    decir("Reiniciando")
    enviar_orden("reiniciar")
    ok = esperar(lambda: leer_estado().get("servidor_iniciado") != previo and app_responde(cfg, 2), 60)
    decir(f"Listo: {url_app(cfg)}" if ok else "No respondió a tiempo; revisá el registro (opción Ver registro).")
    return 0 if ok else 1


def cmd_actualizar():
    corriendo, _ = servicio_corriendo()
    cfg = leer_config()
    if not corriendo:
        decir("Buscando actualizaciones en GitHub…")
        res = revisar(True, cfg)
        estado = leer_estado()
        estado.update({k: v for k, v in res.items() if k != "aplicada"})
        escribir_estado(estado)
        decir(res["mensaje_actualizacion"])
        return 0 if res["actualizacion"] in ("al_dia", "aplicada") else 1
    previa = leer_estado().get("ultima_revision")
    decir("Buscando actualizaciones en GitHub")
    enviar_orden("actualizar")
    esperar(lambda: leer_estado().get("ultima_revision") != previa
            and leer_estado().get("actualizacion") != "buscando", 180)
    estado = leer_estado()
    decir(estado.get("mensaje_actualizacion", "Sin respuesta del servicio"))
    if estado.get("actualizacion") == "aplicada":
        decir("Reiniciando con la versión nueva")
        esperar(lambda: app_responde(cfg, 2), 60)
        v = leer_estado().get("version", {})
        decir(f"Versión actual: {v.get('commit', '')} {v.get('fecha', '')} - {v.get('mensaje', '')}")
    return 0


def cmd_volver():
    corriendo, _ = servicio_corriendo()
    if not puede_volver():
        decir("No hay una versión anterior guardada.")
        return 1
    if not corriendo:
        res = volver_version_anterior()
        estado = leer_estado()
        estado.update({k: v for k, v in res.items() if k != "aplicada"})
        escribir_estado(estado)
        decir(res["mensaje_actualizacion"])
        return 0 if res["actualizacion"] == "restaurada" else 1
    cfg = leer_config()
    previo = leer_estado().get("servidor_iniciado")
    decir("Volviendo a la versión anterior")
    enviar_orden("volver")
    esperar(lambda: leer_estado().get("servidor_iniciado") != previo and app_responde(cfg, 2), 120)
    decir(leer_estado().get("mensaje_actualizacion", ""))
    return 0


def cmd_consola():
    """Corre la app en esta ventana (sin segundo plano) para ver los errores."""
    cmd_configurar()
    if servicio_corriendo()[0]:
        decir("Odonto Ramírez está corriendo en segundo plano: primero detenela (odonto.bat detener).")
        return 1
    cfg = leer_config()
    env = os.environ.copy()
    env.update(entorno_app(cfg))
    decir(f"Odonto Ramírez en {url_app(cfg)} (cerrá esta ventana o Ctrl+C para detenerla)")
    try:
        return subprocess.call([python_consola(), str(RAIZ / "servidor.py")], cwd=RAIZ, env=env)
    except KeyboardInterrupt:
        return 0


def cmd_estado(breve=False):
    corriendo, pid = servicio_corriendo()
    estado = leer_estado()
    cfg = leer_config()
    v = estado.get("version") or version_actual()
    if corriendo:
        linea = f"  Estado: CORRIENDO en {url_app(cfg)}"
        if estado.get("servidor") == "error":
            linea = "  Estado: ERROR - " + estado.get("mensaje", "")
    else:
        linea = "  Estado: DETENIDO"
    decir(linea)
    if v.get("commit"):
        decir(f"  Versión: {v['commit']} del {v.get('fecha', '')}")
    if estado.get("mensaje_actualizacion"):
        decir(f"  GitHub: {estado['mensaje_actualizacion']} (revisado {estado.get('ultima_revision', '')})")
    if corriendo and url_red(cfg):
        decir(f"  Desde otros equipos: {url_red(cfg)}")
    if breve:
        return 0
    decir(f"  Actualización automática: {'sí' if cfg['AUTO_ACTUALIZAR'] == '1' else 'no'}, "
          f"cada {cfg['INTERVALO_MINUTOS']} min, rama {cfg['RAMA']}")
    decir(f"  Visible en: {'la red local (https)' if en_red(cfg) else 'solo esta computadora'}")
    decir("  Actualiza con: descarga directa desde GitHub (no necesita git)")
    if puede_volver():
        decir("  Hay una copia de la versión anterior: se puede volver atrás")
    if corriendo:
        decir(f"  Proceso del servicio: {pid} · iniciado {estado.get('iniciado', '')}")
    decir(f"  Registro: {LOG}")
    return 0


def mostrar_log(lineas=40):
    for archivo in (LOG, LOG_SERVIDOR):
        if archivo.exists():
            decir(f"--- {archivo.name} ---")
            contenido = archivo.read_text(encoding="utf-8", errors="replace").splitlines()
            for linea in contenido[-lineas:]:
                decir(linea)


def cmd_log():
    if ES_WINDOWS and LOG.exists():
        os.startfile(str(LOG))  # se abre con el Bloc de notas
        if LOG_SERVIDOR.exists():
            os.startfile(str(LOG_SERVIDOR))
    else:
        mostrar_log()
    return 0


# ------------------------------------------------------------------ accesos directos (Windows)

ICONO_ICO = RAIZ / "static" / "iconos" / "odonto.ico"


def _q(texto):
    """Escapa comillas simples para PowerShell."""
    return str(texto).replace("'", "''")


def carpeta_especial(nombre):
    """Desktop, Programs (menú Inicio) o Startup, respetando OneDrive y carpetas movidas."""
    if nombre == "Startup" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    r = _powershell(f"[Environment]::GetFolderPath('{nombre}')")
    ruta = (r.stdout or "").strip()
    return Path(ruta) if ruta else None


def crear_acceso(carpeta, argumentos, descripcion, minimizado=False):
    """Acceso directo «Odonto Ramírez» que abre el ícono de la bandeja (sin consola)."""
    acceso = carpeta / "Odonto Ramirez.lnk"
    script = (
        f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{_q(acceso)}');"
        f"$s.TargetPath='{_q(python_sin_ventana())}';"
        f"$s.Arguments='\"{_q(RAIZ / 'bandeja.py')}\" {_q(argumentos)}';"
        f"$s.WorkingDirectory='{_q(RAIZ)}';$s.WindowStyle={7 if minimizado else 1};"
        f"$s.Description='{_q(descripcion)}';"
        + (f"$s.IconLocation='{_q(ICONO_ICO)},0';" if ICONO_ICO.exists() else "")
        + "$s.Save()"
    )
    r = _powershell(script)
    if r.returncode or not acceso.exists():
        log("No se pudo crear el acceso directo: " + (r.stderr or "")[-300:])
        return False
    return True


def autoinicio_activo():
    return ES_WINDOWS and (carpeta_especial("Startup") / "Odonto Ramirez.lnk").exists()


def cmd_autoinicio():
    if not ES_WINDOWS:
        decir("El inicio automático solo está disponible en Windows.")
        return 1
    acceso = carpeta_especial("Startup") / "Odonto Ramirez.lnk"
    if acceso.exists():
        acceso.unlink()
        decir("Inicio automático DESACTIVADO.")
        return 0
    if not crear_acceso(acceso.parent, "", "Odonto Ramírez: ícono en la bandeja", minimizado=True):
        decir("No se pudo crear el acceso directo (mirá el registro).")
        return 1
    decir("Inicio automático ACTIVADO: Odonto Ramírez arranca sola al entrar a Windows.")
    return 0


def cmd_accesos():
    """Accesos directos en el escritorio y en el menú Inicio."""
    if not ES_WINDOWS:
        decir("Los accesos directos solo están disponibles en Windows.")
        return 1
    ok = True
    for nombre in ("Desktop", "Programs"):
        carpeta = carpeta_especial(nombre)
        if carpeta and carpeta.exists():
            ok = crear_acceso(carpeta, "--abrir", "Abrir Odonto Ramírez") and ok
    if autoinicio_activo():  # que el inicio con Windows también abra el ícono
        crear_acceso(carpeta_especial("Startup"), "", "Odonto Ramírez: ícono en la bandeja", minimizado=True)
    decir("Accesos directos «Odonto Ramírez» creados en el escritorio y en el menú Inicio." if ok
          else "No se pudieron crear todos los accesos directos (mirá el registro).")
    return 0 if ok else 1


def _powershell(script):
    return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                          capture_output=True, text=True, errors="replace", creationflags=SIN_VENTANA)


def _como_admin(programa, argumentos):
    """Ejecuta un programa pidiendo permiso de administrador (ventana de UAC) y espera que termine."""
    argumentos = argumentos.replace("'", "''")
    return _powershell(f"Start-Process -FilePath '{programa}' -Verb RunAs -Wait -WindowStyle Hidden "
                       f"-ArgumentList '{argumentos}'")


def nombre_regla(puerto):
    return f"OdontoRamirez-{puerto}"


def firewall_regla_existe(puerto):
    r = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule", f"name={nombre_regla(puerto)}"],
                       capture_output=True, text=True, errors="replace", creationflags=SIN_VENTANA)
    return r.returncode == 0


def perfiles_de_red():
    """[(alias, 'Public'|'Private'|'DomainAuthenticated', indice)] de las conexiones activas."""
    r = _powershell("Get-NetConnectionProfile | ForEach-Object { $_.InterfaceAlias + '|' + "
                    "$_.NetworkCategory + '|' + $_.InterfaceIndex }")
    perfiles = []
    for linea in (r.stdout or "").splitlines():
        partes = linea.strip().split("|")
        if len(partes) == 3:
            perfiles.append((partes[0], partes[1], partes[2]))
    return perfiles


def preguntar(texto, defecto="s"):
    try:
        resp = input(f"  {texto} [{'S/n' if defecto == 's' else 's/N'}]: ").strip().lower()
    except EOFError:
        return defecto == "s"
    return (resp or defecto).startswith("s")


def cmd_red():
    """Diagnostica y configura el acceso desde otros equipos de la misma red (siempre por https)."""
    cmd_configurar()
    cfg = leer_config()
    puerto = cfg["PUERTO_RED"]
    ip = ip_local()
    decir("  Acceso desde otros equipos (celular, otra PC) en la misma red")
    decir("  ------------------------------------------------------------")
    decir(f"  IP de esta PC: {ip or 'no se pudo detectar'}")

    problemas = []
    if not en_red(cfg):
        decir("  [X] La app solo acepta conexiones de esta misma PC (RED=0)")
        problemas.append("red")
    else:
        decir("  [OK] La app acepta conexiones cifradas de la red (RED=1)")

    perfiles = []
    if ES_WINDOWS:
        if firewall_regla_existe(puerto):
            decir(f"  [OK] El Firewall de Windows permite el puerto {puerto} (regla «{nombre_regla(puerto)}»)")
        else:
            decir(f"  [X] El Firewall de Windows no tiene permitido el puerto {puerto}")
            problemas.append("firewall")
        perfiles = perfiles_de_red()
        for alias, categoria, _ in perfiles:
            nombre = {"Public": "PÚBLICA", "Private": "privada", "DomainAuthenticated": "de dominio"}.get(categoria, categoria)
            decir(f"  [{'X' if categoria == 'Public' else 'OK'}] Red «{alias}»: {nombre}")
        if any(p[1] == "Public" for p in perfiles):
            problemas.append("publica")

    corriendo, _ = servicio_corriendo()
    if corriendo and en_red(cfg) and ip:
        import socket
        try:
            socket.create_connection((ip, int(puerto)), timeout=3).close()
            decir(f"  [OK] La app responde en https://{ip}:{puerto}")
        except OSError:
            decir(f"  [X] La app no responde en https://{ip}:{puerto}")
    elif not corriendo:
        decir("  [!] La app no está corriendo")

    if not problemas:
        decir("")
        decir(f"  Todo listo. Desde el otro equipo abrí:  https://{ip}:{puerto}/conectar")
        decir("  Esa página explica cómo instalar el certificado del consultorio (una sola vez por equipo).")
        decir("  Si no abre: los dos equipos tienen que estar en el mismo Wi-Fi/router, y puede que un")
        decir("  antivirus con firewall propio (ESET, Kaspersky, Avast...) lo esté bloqueando.")
        return 0

    decir("")
    if not preguntar("¿Configurar ahora para que se pueda entrar desde otros equipos?"):
        return 0

    if "red" in problemas:
        guardar_en_env("RED", "1")
        decir("  - RED=1 guardado en odonto.env")

    if "firewall" in problemas:
        decir("  - Windows va a pedir permiso de administrador para abrir el puerto en el Firewall…")
        _como_admin("netsh", f"advfirewall firewall add rule name={nombre_regla(puerto)} dir=in "
                             f"action=allow protocol=TCP localport={puerto} profile=private,domain")
        if firewall_regla_existe(puerto):
            decir(f"  - Puerto {puerto} permitido en redes privadas")
        else:
            decir("  - No se pudo crear la regla (¿se canceló el permiso?). Volvé a intentar con la opción R.")

    if "publica" in problemas:
        decir("")
        decir("  Tu conexión está marcada como red PÚBLICA. Windows bloquea las conexiones entrantes")
        decir("  en redes públicas. En el consultorio conviene marcarla como PRIVADA.")
        if preguntar("¿Marcar la red como privada? (solo si es tu red de confianza)"):
            for alias, categoria, indice in perfiles:
                if categoria == "Public":
                    _como_admin("powershell", f"-NoProfile -Command Set-NetConnectionProfile "
                                              f"-InterfaceIndex {indice} -NetworkCategory Private")
            decir("  - Listo" if not any(p[1] == "Public" for p in perfiles_de_red())
                  else "  - No se pudo cambiar. Hacelo a mano: Configuración de Windows → Red e Internet → "
                       "Wi-Fi o Ethernet → tu red → Tipo de perfil de red: Privada")

    if "red" in problemas:
        decir("")
        cmd_reiniciar() if servicio_corriendo()[0] else cmd_iniciar()
    decir("")
    decir(f"  Desde el otro equipo abrí:  https://{ip_local()}:{leer_config()['PUERTO_RED']}/conectar")
    decir("  Ahí se explica cómo instalar el certificado del consultorio (una sola vez por equipo).")
    return 0


def cmd_clave(argumentos):
    """Contraseña provisoria para un usuario que no puede entrar (solo desde esta PC)."""
    from app import crear_app
    import usuarios
    if not argumentos:
        decir("Uso: odonto.bat clave USUARIO")
        return 1
    app = crear_app({"SECRET_KEY": clave_secreta(), "SIN_TAREAS": True})
    with app.app_context():
        provisoria = usuarios.clave_provisoria(argumentos[0])
    if not provisoria:
        decir(f"No existe el usuario «{argumentos[0]}».")
        return 1
    decir(f"Contraseña provisoria de «{argumentos[0]}»: {provisoria}")
    decir("Al entrar, la app le va a pedir que elija una nueva.")
    return 0


def main(argv):
    if not argv:
        decir(__doc__)
        return 0
    cmd, opciones = argv[0], set(argv[1:])
    if cmd == "supervisar":
        Supervisor().correr()
        return 0
    comandos = {
        "iniciar": lambda: cmd_iniciar(abrir="--abrir" in opciones),
        "detener": cmd_detener,
        "reiniciar": cmd_reiniciar,
        "actualizar": cmd_actualizar,
        "estado": lambda: cmd_estado(breve="--breve" in opciones),
        "abrir": lambda: (abrir_app(), 0)[1],
        "log": cmd_log,
        "autoinicio": cmd_autoinicio,
        "configurar": cmd_configurar,
        "red": cmd_red,
        "accesos": cmd_accesos,
        "volver": cmd_volver,
        "consola": cmd_consola,
        "clave": lambda: cmd_clave(argv[1:]),
    }
    if cmd not in comandos:
        decir(f"Comando desconocido: {cmd}\n{__doc__}")
        return 2
    return comandos[cmd]()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
