# Consultorio Odontológico Ramírez

Programa odontológico para la PC del consultorio (Windows) y el celular (Android): pacientes, ficha clínica, odontograma, agenda, caja, presupuestos y documentos en PDF. Tiene la misma estructura que ArteSana y RiplayWEB: corre en segundo plano, con un ícono junto al reloj, y se actualiza desde este repositorio.

> **Antes de cargar pacientes reales:** probalo con los datos de ejemplo, hacé un respaldo y restauralo en otra PC, y revisá los textos de los consentimientos. La lista completa está en [Antes de usarlo con pacientes reales](#antes-de-usarlo-con-pacientes-reales).

## Instalación

1. En GitHub: **Code → Download ZIP** y descomprimilo donde quieras (o `git clone`). No hace falta tener Git.
2. Doble clic en **`odonto.bat`**. La primera vez instala lo necesario, incluso Python, solo para tu usuario.
3. Se abre el navegador con la primera configuración: datos del consultorio, tu usuario administrador y la **clave de respaldo**.

**Anotá la clave de respaldo en papel, fuera de la PC.** Sin ella no se puede abrir ningún respaldo, y nadie la puede recuperar.

## El ícono junto al reloj

Clic: abre el programa. Clic derecho: iniciar, detener, reiniciar, actualizar, volver a la versión anterior, usar desde otros equipos, ver registro e iniciar con Windows. Si no lo ves, tocá la flechita **^** de la bandeja.

También se puede usar por comandos: `odonto.bat menu`, `iniciar`, `detener`, `reiniciar`, `actualizar`, `volver`, `red`, `estado`, `consola` (muestra los errores) y `clave USUARIO` (contraseña provisoria para quien no puede entrar).

## Actualizaciones desde GitHub

Revisa GitHub al iniciar y cada 30 minutos. Compara archivo por archivo, baja los que cambiaron, verifica cada uno, guarda copia de lo que reemplaza y recién ahí actualiza. Si algo falla, deja todo como estaba.

- **No se actualiza solo si alguien usó el programa en los últimos 10 minutos**, para no reiniciarse en medio de una consulta. A mano se puede siempre, desde Configuración.
- Antes de cada actualización respalda los datos.
- Nunca toca `instance` (tus datos) ni `odonto.env` (tu configuración).
- Si el repositorio es privado, poné en `odonto.env` un token de solo lectura de «Contents»: `GITHUB_TOKEN=...`

Todo lo que se suba a la rama `main` llega a la PC del consultorio.

## Usarlo desde el celular

1. En la PC: clic derecho en el ícono → **Usar desde otros equipos de la red…**. Activa el acceso y abre el puerto del firewall.
2. En el celular, en el mismo Wi-Fi: abrí `https://IP-DE-LA-PC:5443/conectar`. Esa página explica cómo instalar el certificado del consultorio, una sola vez.
3. Entrá con tu usuario. En Chrome: ⋮ → **Instalar aplicación**.

La conexión por red va siempre cifrada (https). Conviene reservar la IP de la PC en el router: si cambia, hay que volver a instalar la app en el celular.

### Sin conexión

En el menú, **Modo sin conexión** guarda en ese dispositivo una copia cifrada con un PIN. Si se corta el Wi-Fi o se apaga la PC:

| Se puede | Necesita conexión |
|---|---|
| Ver pacientes, ficha médica, últimas 3 consultas y agenda (60 días) | Odontograma |
| Registrar pacientes y corregir sus datos | Caja, presupuestos y pagos |
| Agendar citas y cambiar su estado | Recetas, certificados y todo PDF |
| Registrar consultas | Usuarios y configuración |

Al volver la conexión, los cambios se envían desde esa misma pantalla. Si dos equipos tocaron **campos distintos**, se juntan los dos cambios. Si tocaron **el mismo campo**, o agendaron el mismo horario, queda lo del consultorio y aparece en **Conflictos** para elegir. Reenviar después de un corte no duplica nada.

## Roles

| | Administrador | Médico | Recepción |
|---|---|---|---|
| Datos personales, agenda, presupuestos y pagos | Sí | Sí | Sí |
| Ficha médica, consultas, odontograma, recetas y certificados | Sí | Sí | — |
| Caja diaria, gastos y cierre | Sí | — | Sí |
| Informes, usuarios, respaldos, configuración, registro de accesos | Sí | — | — |

## Varios médicos

En **Médicos → Agregar médico** se carga cada uno con su usuario, registro profesional, especialidad y, si hace falta, su propio horario.

- **Agenda:** una columna por médico, con su color. Cada médico abre en la suya y puede ver la de todos. Dos médicos pueden atender a la misma hora; uno solo no puede tener dos citas superpuestas.
- **Pacientes:** cada uno puede tener un médico tratante, y la lista se filtra por médico. La historia clínica es compartida: todos los médicos ven todas las fichas, y queda registrado quién las vio.
- **Documentos:** salen con el nombre y registro del médico elegido.
- **Informes:** citas atendidas, tratamientos aceptados y cobrado por cada médico.
- Si un médico deja de atender, se desactiva su usuario: sus consultas y pacientes se conservan.

## Seguridad y respaldos

- Datos personales, ficha médica, consultas, motivos de cita y documentos se guardan **cifrados** (AES-256). Los importes, fechas, códigos del odontograma y nombres de tratamientos quedan sin cifrar, asociados a un número de paciente.
- La clave de esos datos está en `instance\clave_datos`, en la misma PC. Protege una copia suelta de la base, **no una PC robada y encendida con tu sesión de Windows**. Para eso, poné contraseña a Windows y activá BitLocker.
- Contraseñas de 10 caracteres o más, bloqueo de 15 minutos tras 5 intentos fallidos, cierre por inactividad y registro de quién vio o cambió cada ficha.
- **Respaldos automáticos** cada 4 horas si hubo cambios, cifrados, en `instance\respaldos`. Se conservan 30 días y uno por mes durante un año.
- Para no depender de un solo disco, poné `RESPALDO_EXTRA=` en `odonto.env` con una carpeta de un pendrive, OneDrive o Google Drive.
- Consultas, pagos y documentos no se borran: se anulan y quedan a la vista.
- La historia clínica exportada en PDF lleva contraseña. Las recetas, recibos y certificados salen sin contraseña, para imprimir.

**PC nueva:** instalá, y en la primera configuración elegí *Ya usaba el programa: restaurar un respaldo*.

## Antes de usarlo con pacientes reales

- [ ] Probar cada pantalla con los pacientes de ejemplo y después borrarlos (Configuración).
- [ ] Crear un respaldo, restaurarlo en otra PC y comprobar que se ve todo.
- [ ] Configurar `RESPALDO_EXTRA`, contraseña de Windows y BitLocker.
- [ ] Que el odontólogo revise los textos de consentimiento, y un asesor legal los requisitos de datos personales e historia clínica en Paraguay.
- [ ] Cargar precios, horario de atención y número de registro profesional.
- [ ] Probar en el celular: certificado, instalación, corte de Wi-Fi y sincronización.

Los recibos son comprobantes internos: no reemplazan a la factura legal.

## Desarrollo

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt pytest Pillow
.venv/bin/python -m pytest          # pruebas automáticas
.venv/bin/python servidor.py        # http://127.0.0.1:5050
```

```
odonto.bat          instala la primera vez y abre el ícono de la bandeja
bandeja.py          ícono junto al reloj            servicio.py    segundo plano, vigilancia y actualización
actualizador.py     descarga verificada de GitHub   servidor.py    http local y https para la red
app.py              ingreso, inicio, configuración  red.py         certificado propio y servidor https
db.py               base SQLite y migraciones       cifrado.py     cifrado de datos y respaldos
comun.py            permisos, auditoría, fusión     usuarios.py    usuarios, contraseñas, registro
pacientes.py        ficha y consultas               odontograma.py numeración FDI e historial
agenda.py           citas y recordatorios           caja.py        presupuestos, pagos, cierre, informes
documentos.py       recetas y certificados          pdfs.py        armado de los PDF
sincro.py           sincronización y conflictos     respaldos.py   copias automáticas y restauración
```
