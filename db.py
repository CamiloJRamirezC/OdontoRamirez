"""Base de datos centralizada: un solo archivo SQLite en la PC del consultorio (instance/odonto.db).

Las columnas `datos` guardan JSON cifrado (ver cifrado.py). Las tablas y columnas nuevas se crean
solas al actualizar, sin tocar lo que ya está cargado.
"""
import os
import sqlite3
from contextlib import contextmanager

from flask import current_app, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS usuarios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    usuario TEXT NOT NULL UNIQUE COLLATE NOCASE,
    nombre TEXT NOT NULL,
    clave TEXT NOT NULL,
    rol TEXT NOT NULL,
    activo INTEGER NOT NULL DEFAULT 1,
    atiende INTEGER NOT NULL DEFAULT 0,
    registro TEXT NOT NULL DEFAULT '',
    especialidad TEXT NOT NULL DEFAULT '',
    debe_cambiar INTEGER NOT NULL DEFAULT 0,
    sesion INTEGER NOT NULL DEFAULT 1,
    intentos INTEGER NOT NULL DEFAULT 0,
    bloqueado_hasta TEXT,
    ultimo_acceso TEXT
);
CREATE TABLE IF NOT EXISTS pacientes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid TEXT NOT NULL UNIQUE,
    activo INTEGER NOT NULL DEFAULT 1,
    ejemplo INTEGER NOT NULL DEFAULT 0,
    creado TEXT NOT NULL,
    actualizado TEXT NOT NULL,
    datos TEXT NOT NULL,
    medico TEXT
);
CREATE TABLE IF NOT EXISTS consultas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid TEXT NOT NULL UNIQUE,
    paciente_id INTEGER NOT NULL REFERENCES pacientes(id),
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
    fecha TEXT NOT NULL,
    creado TEXT NOT NULL,
    datos TEXT NOT NULL,
    anulada INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_consultas ON consultas(paciente_id, fecha);
CREATE TABLE IF NOT EXISTS odontograma (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paciente_id INTEGER NOT NULL REFERENCES pacientes(id),
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
    fecha TEXT NOT NULL,
    creado TEXT NOT NULL,
    pieza INTEGER NOT NULL,
    superficie TEXT NOT NULL DEFAULT '',
    condicion TEXT NOT NULL,
    estado TEXT NOT NULL DEFAULT 'realizado',
    accion TEXT NOT NULL DEFAULT 'poner',
    grupo TEXT NOT NULL,
    nota TEXT
);
CREATE INDEX IF NOT EXISTS ix_odontograma ON odontograma(paciente_id, fecha, id);
CREATE TABLE IF NOT EXISTS citas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid TEXT NOT NULL UNIQUE,
    paciente_id INTEGER NOT NULL REFERENCES pacientes(id),
    profesional_id INTEGER NOT NULL REFERENCES usuarios(id),
    inicio TEXT NOT NULL,
    fin TEXT NOT NULL,
    estado TEXT NOT NULL DEFAULT 'agendada',
    recordar_horas INTEGER NOT NULL DEFAULT 24,
    recordado TEXT,
    datos TEXT NOT NULL,
    creado TEXT NOT NULL,
    actualizado TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_citas ON citas(inicio);
CREATE INDEX IF NOT EXISTS ix_citas_paciente ON citas(paciente_id, inicio);
CREATE TABLE IF NOT EXISTS tratamientos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre TEXT NOT NULL UNIQUE,
    precio INTEGER NOT NULL DEFAULT 0,
    activo INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS presupuestos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paciente_id INTEGER NOT NULL REFERENCES pacientes(id),
    profesional_id INTEGER NOT NULL REFERENCES usuarios(id),
    fecha TEXT NOT NULL,
    estado TEXT NOT NULL DEFAULT 'pendiente',
    descuento INTEGER NOT NULL DEFAULT 0,
    validez_dias INTEGER NOT NULL DEFAULT 30,
    notas TEXT
);
CREATE TABLE IF NOT EXISTS presupuesto_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    presupuesto_id INTEGER NOT NULL REFERENCES presupuestos(id) ON DELETE CASCADE,
    pieza TEXT NOT NULL DEFAULT '',
    descripcion TEXT NOT NULL,
    cantidad INTEGER NOT NULL DEFAULT 1,
    precio INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS pagos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paciente_id INTEGER NOT NULL REFERENCES pacientes(id),
    presupuesto_id INTEGER REFERENCES presupuestos(id),
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
    fecha TEXT NOT NULL,
    creado TEXT NOT NULL,
    monto INTEGER NOT NULL CHECK (monto > 0),
    metodo TEXT NOT NULL,
    referencia TEXT NOT NULL DEFAULT '',
    anulado TEXT,
    motivo_anulacion TEXT
);
CREATE INDEX IF NOT EXISTS ix_pagos ON pagos(fecha);
CREATE TABLE IF NOT EXISTS movimientos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
    fecha TEXT NOT NULL,
    creado TEXT NOT NULL,
    tipo TEXT NOT NULL,
    categoria TEXT NOT NULL,
    descripcion TEXT NOT NULL,
    monto INTEGER NOT NULL CHECK (monto > 0),
    metodo TEXT NOT NULL,
    anulado TEXT,
    motivo_anulacion TEXT
);
CREATE INDEX IF NOT EXISTS ix_movimientos ON movimientos(fecha);
CREATE TABLE IF NOT EXISTS cierres (
    fecha TEXT PRIMARY KEY,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
    creado TEXT NOT NULL,
    inicial INTEGER NOT NULL,
    esperado INTEGER NOT NULL,
    contado INTEGER NOT NULL,
    nota TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS documentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    paciente_id INTEGER NOT NULL REFERENCES pacientes(id),
    profesional_id INTEGER NOT NULL REFERENCES usuarios(id),
    tipo TEXT NOT NULL,
    fecha TEXT NOT NULL,
    creado TEXT NOT NULL,
    datos TEXT NOT NULL,
    anulado INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_documentos ON documentos(paciente_id);
CREATE TABLE IF NOT EXISTS auditoria (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fecha TEXT NOT NULL,
    usuario_id INTEGER,
    usuario TEXT NOT NULL DEFAULT '',
    accion TEXT NOT NULL,
    paciente_id INTEGER,
    detalle TEXT,
    ip TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_auditoria ON auditoria(paciente_id);
CREATE TABLE IF NOT EXISTS sincro_ops (
    id TEXT PRIMARY KEY,
    fecha TEXT NOT NULL,
    usuario_id INTEGER NOT NULL,
    resultado TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conflictos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fecha TEXT NOT NULL,
    usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
    tipo TEXT NOT NULL,
    paciente_id INTEGER,
    cita_id INTEGER,
    datos TEXT NOT NULL,
    resuelto TEXT
);
CREATE TABLE IF NOT EXISTS configuracion (
    clave TEXT PRIMARY KEY,
    valor TEXT NOT NULL
);
"""

# Columnas agregadas después de la primera versión: {"tabla": [("columna", "TIPO"), ...]}
COLUMNAS_NUEVAS = {
    "usuarios": [("horario", "TEXT")],            # horario propio del médico; vacío = el del consultorio
    "pacientes": [("tratante_id", "INTEGER")],    # médico tratante
}


class ErrorDeIntegridad(Exception):
    """Nombre repetido o dato referenciado por otro registro."""


def ruta():
    return os.path.join(current_app.instance_path, "odonto.db")


def abrir(archivo):
    conn = sqlite3.connect(archivo, timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = FULL")
    return conn


def conexion():
    if "db_conn" not in g:
        g.db_conn = abrir(ruta())
    return g.db_conn


def cerrar(_exc=None):
    conn = g.pop("db_conn", None)
    if conn is not None:
        conn.close()


def consultar(sql, params=()):
    return [dict(f) for f in conexion().execute(sql, params).fetchall()]


def consultar_uno(sql, params=()):
    fila = conexion().execute(sql, params).fetchone()
    return dict(fila) if fila else None


def valor(sql, params=(), defecto=0):
    fila = conexion().execute(sql, params).fetchone()
    return defecto if fila is None or fila[0] is None else fila[0]


def ejecutar(sql, params=()):
    """Devuelve el id de la fila insertada (o las filas afectadas en un UPDATE/DELETE)."""
    try:
        cur = conexion().execute(sql, params)
    except sqlite3.IntegrityError as e:
        raise ErrorDeIntegridad(str(e)) from e
    return cur.lastrowid if sql.lstrip()[:6].upper() == "INSERT" else cur.rowcount


def insertar(tabla, **campos):
    nombres = ", ".join(campos)
    marcas = ", ".join("?" * len(campos))
    return ejecutar(f"INSERT INTO {tabla} ({nombres}) VALUES ({marcas})", tuple(campos.values()))


@contextmanager
def lote():
    """Todo o nada. Toma el turno de escritura al empezar, así dos equipos no se pisan
    entre que se verifica algo (ej. un horario libre) y se guarda."""
    conn = conexion()
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def crear_tablas():
    conn = conexion()
    conn.executescript(SCHEMA)
    for tabla, columnas in COLUMNAS_NUEVAS.items():
        existentes = {f["name"] for f in conn.execute(f"PRAGMA table_info({tabla})")}
        for nombre, tipo in columnas:
            if nombre not in existentes:
                conn.execute(f"ALTER TABLE {tabla} ADD COLUMN {nombre} {tipo}")


def obtener_config(clave, defecto=""):
    fila = consultar_uno("SELECT valor FROM configuracion WHERE clave = ?", (clave,))
    return fila["valor"] if fila else defecto


def guardar_config(clave, valor_nuevo):
    ejecutar("INSERT INTO configuracion (clave, valor) VALUES (?, ?) "
             "ON CONFLICT (clave) DO UPDATE SET valor = excluded.valor", (clave, str(valor_nuevo)))
