-- Bootstrap del database del logger (da eseguire una volta come amministratore):
--   mariadb -u root -p < sql/bootstrap.sql
-- Le tabelle vengono comunque create/migrate automaticamente all'avvio del logger
-- (tag_logger/schema.py); questo script serve a creare database e utente con i soli
-- privilegi necessari. Cambiare la password prima dell'uso.

CREATE DATABASE IF NOT EXISTS scada CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

CREATE USER IF NOT EXISTS 'scada_logger'@'%' IDENTIFIED BY 'change-me';
GRANT SELECT, INSERT, CREATE, ALTER, INDEX ON scada.* TO 'scada_logger'@'%';
FLUSH PRIVILEGES;

USE scada;

-- Deve restare identica alla migrazione 1 in src/tag_logger/schema.py (verificato da un test).
CREATE TABLE IF NOT EXISTS tag_log (
    id             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    tag_name       VARCHAR(128)    NOT NULL,
    `value`        DOUBLE          NULL COMMENT 'valori numerici e booleani (0/1)',
    value_text     VARCHAR(1024)   NULL COMMENT 'valori stringa',
    quality        ENUM('GOOD','UNCERTAIN','BAD') NOT NULL,
    timestamp_utc  DATETIME(6)     NOT NULL COMMENT 'sempre UTC',
    PRIMARY KEY (id),
    KEY ix_tag_log_tag_time (tag_name, timestamp_utc),
    KEY ix_tag_log_time (timestamp_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Esempio di consultazione con conversione all'ora locale (richiede le tabelle timezone caricate):
--   SELECT tag_name, `value`, quality,
--          CONVERT_TZ(timestamp_utc, '+00:00', 'Europe/Rome') AS ora_locale
--   FROM tag_log WHERE tag_name = 'Tank_Level' ORDER BY timestamp_utc DESC LIMIT 100;
