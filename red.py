"""Conexión cifrada para el celular y otras PC del consultorio.

La app crea su propio certificado: una «autoridad» del consultorio (se instala una sola vez en
cada equipo) y un certificado para la dirección de esta PC, que se renueva solo si cambia la IP.
La autoridad queda limitada a redes privadas: no sirve para hacerse pasar por sitios de internet.
"""
import ipaddress
import socket
import ssl
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from werkzeug.serving import ThreadedWSGIServer, WSGIRequestHandler

PRIVADAS = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16"]


def direcciones():
    ips = {"127.0.0.1"}
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))   # no envía datos: solo elige la interfaz de salida
        ips.add(s.getsockname()[0])
    except OSError:
        pass
    finally:
        s.close()
    try:
        ips.update(i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET))
    except OSError:
        pass
    redes = [ipaddress.ip_network(r) for r in PRIVADAS]
    return sorted(ip for ip in ips if any(ipaddress.ip_address(ip) in r for r in redes))


def _guardar(ruta, datos):
    ruta.touch(mode=0o600, exist_ok=True)
    ruta.write_bytes(datos)


def _pem(clave):
    return clave.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                               serialization.NoEncryption())


def autoridad(carpeta):
    c = Path(carpeta) / "certificados"
    c.mkdir(parents=True, exist_ok=True)
    crt, key = c / "autoridad.crt", c / "autoridad.key"
    if crt.exists() and key.exists():
        return (x509.load_pem_x509_certificate(crt.read_bytes()),
                serialization.load_pem_private_key(key.read_bytes(), None))
    clave = ec.generate_private_key(ec.SECP256R1())
    nombre = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Odonto Ramirez ({socket.gethostname()[:30]})"),
                        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Consultorio Odontologico Ramirez")])
    ahora = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(nombre).issuer_name(nombre).public_key(clave.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(ahora - timedelta(days=1)).not_valid_after(ahora + timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(clave.public_key()), critical=False)
            .add_extension(x509.NameConstraints(
                permitted_subtrees=[x509.IPAddress(ipaddress.ip_network(r)) for r in PRIVADAS]
                + [x509.DNSName("local"), x509.DNSName("localhost")], excluded_subtrees=None), critical=True)
            .sign(clave, hashes.SHA256()))
    _guardar(key, _pem(clave))
    _guardar(crt, cert.public_bytes(serialization.Encoding.PEM))
    return cert, clave


def certificado(carpeta):
    """Rutas (crt, key) del certificado de esta PC; lo renueva si cambió la IP o está por vencer."""
    ca, ca_key = autoridad(carpeta)
    c = Path(carpeta) / "certificados"
    crt, key, ips = c / "servidor.crt", c / "servidor.key", direcciones()
    if crt.exists() and key.exists():
        actual = x509.load_pem_x509_certificate(crt.read_bytes())
        san = actual.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        vigentes = {str(ip) for ip in san.get_values_for_type(x509.IPAddress)}
        falta = actual.not_valid_after_utc - datetime.now(timezone.utc)
        if set(ips) <= vigentes and falta > timedelta(days=30) and actual.issuer == ca.subject:
            return crt, key
    clave, ahora = ec.generate_private_key(ec.SECP256R1()), datetime.now(timezone.utc)
    nombres = [x509.IPAddress(ipaddress.ip_address(ip)) for ip in ips] + [x509.DNSName("localhost")]
    equipo = "".join(ch for ch in socket.gethostname().lower() if ch.isascii() and (ch.isalnum() or ch == "-"))
    if equipo:
        nombres.append(x509.DNSName(f"{equipo}.local"))
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Odonto Ramirez")]))
            .issuer_name(ca.subject).public_key(clave.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(ahora - timedelta(days=1)).not_valid_after(ahora + timedelta(days=397))
            .add_extension(x509.SubjectAlternativeName(nombres), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    _guardar(key, _pem(clave))
    _guardar(crt, cert.public_bytes(serialization.Encoding.PEM))
    return crt, key


class _Manejador(WSGIRequestHandler):
    timeout = 60
    server_version, sys_version = "OdontoRamirez", ""

    def log_request(self, *a, **kw):
        pass


class ServidorSeguro(ThreadedWSGIServer):
    """https con hilos. El saludo TLS se hace en el hilo de cada conexión: un equipo lento no traba a los demás."""
    daemon_threads = True

    def __init__(self, host, puerto, app, crt, key):
        super().__init__(host, puerto, app, _Manejador)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(crt, key)
        self.ssl_context = ctx   # Werkzeug lo usa para saber que el esquema es https
        self.socket = ctx.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)

    def handle_error(self, request, client_address):
        import sys
        if not isinstance(sys.exc_info()[1], (OSError, ssl.SSLError)):
            super().handle_error(request, client_address)
