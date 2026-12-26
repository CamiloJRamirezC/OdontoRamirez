"""Servidor web de Odonto Ramírez para correr en la PC del consultorio.

Lo inicia servicio.py; no hace falta ejecutarlo a mano.
- En esta PC: http://127.0.0.1:PORT (waitress), solo accesible desde esta misma máquina.
- Desde la red (si RED=1): https://IP:PUERTO_RED, siempre cifrado.
"""
import os
import threading

from app import app
import respaldos

puerto = int(os.environ.get("PORT", "5050"))

if __name__ == "__main__":
    threading.Thread(target=respaldos.tarea, args=(app,), daemon=True).start()

    if os.environ.get("RED") == "1":
        import red
        puerto_red = int(os.environ.get("PUERTO_RED", "5443"))
        try:
            crt, key = red.certificado(app.instance_path)
            seguro = red.ServidorSeguro("0.0.0.0", puerto_red, app, str(crt), str(key))
            threading.Thread(target=seguro.serve_forever, daemon=True).start()
            print(f"Odonto Ramírez en https://{'/'.join(red.direcciones())}:{puerto_red}", flush=True)
        except (OSError, SystemExit) as e:
            print(f"No se pudo abrir el acceso desde la red (puerto {puerto_red}): {e}", flush=True)

    print(f"Odonto Ramírez en http://127.0.0.1:{puerto}", flush=True)
    try:
        from waitress import serve
        serve(app, host="127.0.0.1", port=puerto, threads=8, ident="OdontoRamirez")
    except ImportError:
        from werkzeug.serving import run_simple
        run_simple("127.0.0.1", puerto, app, threaded=True, use_reloader=False)
