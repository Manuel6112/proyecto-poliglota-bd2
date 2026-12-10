-- =====================================================================
-- Script MySQL: Tienda en línea
-- Contiene ERRORES INTENCIONALES para demostrar la autocorrección:
--   (1) Tipo mal escrito: VARCHR
--   (2) Falta una coma entre columnas en `productos`
--   (3) `pedidos` se crea ANTES que `clientes` (orden incorrecto de FK)
--   (4) FK que referencia una columna inexistente: clientes(id)
--   (5) Paréntesis sin cerrar en `detalle_pedido`
-- =====================================================================
CREATE DATABASE IF NOT EXISTS tienda;
USE tienda;

SET FOREIGN_KEY_CHECKS = 1;

CREATE TABLE `categorias` (
  `id_categoria` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `nombre` VARCHR(60) NOT NULL UNIQUE,
  `descripcion` TEXT,
  PRIMARY KEY (`id_categoria`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `productos` (
  `id_producto` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `id_categoria` INT UNSIGNED NOT NULL,
  `nombre` VARCHAR(120) NOT NULL
  `precio` DECIMAL(10,2) NOT NULL CHECK (`precio` > 0),
  `stock` SMALLINT UNSIGNED NOT NULL DEFAULT 0,
  `creado_en` DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id_producto`),
  CONSTRAINT `fk_prod_cat` FOREIGN KEY (`id_categoria`) REFERENCES `categorias`(`id_categoria`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Error (3): la tabla hija se crea antes que su padre
CREATE TABLE `pedidos` (
  `id_pedido` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `id_cliente` INT UNSIGNED NOT NULL,
  `fecha` DATETIME NOT NULL,
  `estado` ENUM('pendiente','pagado','enviado','entregado') NOT NULL DEFAULT 'pendiente',
  `total` DECIMAL(12,2) NOT NULL DEFAULT 0,
  PRIMARY KEY (`id_pedido`),
  CONSTRAINT `fk_ped_cli` FOREIGN KEY (`id_cliente`) REFERENCES `clientes`(`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `clientes` (
  `id_cliente` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `nombre` VARCHAR(80) NOT NULL,
  `apellido` VARCHAR(80) NOT NULL,
  `email` VARCHAR(120) NOT NULL UNIQUE,
  `telefono` VARCHAR(20),
  `fecha_registro` DATE NOT NULL,
  PRIMARY KEY (`id_cliente`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Relación 1:N fuerte (candidata a embeberse en MongoDB)
CREATE TABLE `direcciones` (
  `id_direccion` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `id_cliente` INT UNSIGNED NOT NULL,
  `direccion` VARCHAR(150) NOT NULL,
  `ciudad` VARCHAR(60) NOT NULL,
  `es_principal` TINYINT(1) NOT NULL DEFAULT 0,
  PRIMARY KEY (`id_direccion`),
  CONSTRAINT `fk_dir_cli` FOREIGN KEY (`id_cliente`) REFERENCES `clientes`(`id_cliente`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Tabla puente N:M entre pedidos y productos
CREATE TABLE `detalle_pedido` (
  `id_pedido` INT UNSIGNED NOT NULL,
  `id_producto` INT UNSIGNED NOT NULL,
  `cantidad` INT NOT NULL CHECK (`cantidad` BETWEEN 1 AND 20),
  `precio_unitario` DECIMAL(10,2) NOT NULL,
  PRIMARY KEY (`id_pedido`, `id_producto`,
  CONSTRAINT `fk_det_ped` FOREIGN KEY (`id_pedido`) REFERENCES `pedidos`(`id_pedido`),
  CONSTRAINT `fk_det_prod` FOREIGN KEY (`id_producto`) REFERENCES `productos`(`id_producto`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Datos de ejemplo (el texto 'SERIAL' dentro del literal no debe afectar la detección)
INSERT INTO `categorias` (`nombre`, `descripcion`) VALUES ('Tecnología', 'Equipos SERIAL y RETURNING :: demo');
