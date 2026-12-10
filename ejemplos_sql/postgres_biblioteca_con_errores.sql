-- =====================================================================
-- Script PostgreSQL: Biblioteca universitaria
-- Contiene ERRORES INTENCIONALES para demostrar la autocorrección:
--   (1) Tipo mal escrito: INTEGR
--   (2) Coma sobrante antes del paréntesis de cierre en `autores`
--   (3) FK hacia una columna inexistente: socios(id)
--   (4) Palabra clave mal escrita: REFERENCES → REFERENCIAS
--   (5) Tipo de FK incompatible: VARCHAR contra INTEGER
-- =====================================================================
CREATE TYPE estado_prestamo AS ENUM ('activo', 'devuelto', 'vencido');

CREATE TABLE autores (
    id_autor      SERIAL PRIMARY KEY,
    nombre        VARCHAR(100) NOT NULL,
    nacionalidad  VARCHAR(60),
    fecha_nacimiento DATE,
);

CREATE TABLE editoriales (
    id_editorial  SERIAL PRIMARY KEY,
    nombre        VARCHAR(100) NOT NULL UNIQUE,
    pais          VARCHAR(60) NOT NULL
);

CREATE TABLE libros (
    id_libro      SERIAL PRIMARY KEY,
    isbn          VARCHAR(20) NOT NULL UNIQUE,
    titulo        VARCHAR(200) NOT NULL,
    anio_publicacion INTEGR CHECK (anio_publicacion BETWEEN 1500 AND 2026),
    id_editorial  INTEGER NOT NULL REFERENCIAS editoriales(id_editorial),
    precio        NUMERIC(10,2) CHECK (precio >= 0),
    metadatos     JSONB DEFAULT '{}'::jsonb
);

-- Tabla puente N:M libros <-> autores con atributo propio
CREATE TABLE libro_autor (
    id_libro  INTEGER NOT NULL REFERENCES libros(id_libro) ON DELETE CASCADE,
    id_autor  VARCHAR(10) NOT NULL REFERENCES autores(id_autor),
    rol       VARCHAR(30) NOT NULL DEFAULT 'principal' CHECK (rol IN ('principal', 'coautor', 'editor')),
    PRIMARY KEY (id_libro, id_autor)
);

CREATE TABLE socios (
    id_socio      SERIAL PRIMARY KEY,
    nombre        VARCHAR(100) NOT NULL,
    email         VARCHAR(120) NOT NULL UNIQUE,
    telefono      VARCHAR(20),
    fecha_alta    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Ejemplares físicos de cada libro: relación 1:N fuerte
CREATE TABLE ejemplares (
    id_ejemplar   SERIAL PRIMARY KEY,
    id_libro      INTEGER NOT NULL REFERENCES libros(id_libro),
    codigo_barras VARCHAR(30) NOT NULL UNIQUE,
    ubicacion     VARCHAR(50)
);

CREATE TABLE prestamos (
    id_prestamo       BIGSERIAL PRIMARY KEY,
    id_socio          INTEGER NOT NULL REFERENCES socios(id),
    id_ejemplar       INTEGER NOT NULL REFERENCES ejemplares(id_ejemplar),
    fecha_prestamo    DATE NOT NULL DEFAULT CURRENT_DATE,
    fecha_devolucion  DATE,
    estado            estado_prestamo NOT NULL DEFAULT 'activo',
    CHECK (fecha_devolucion IS NULL OR fecha_devolucion >= fecha_prestamo)
);

COMMENT ON TABLE prestamos IS 'Préstamos de ejemplares a socios';
