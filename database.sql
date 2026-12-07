CREATE DATABASE IF NOT EXISTS parking_intelligent
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_unicode_ci;

USE parking_intelligent;

CREATE TABLE IF NOT EXISTS vehicles (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    plate VARCHAR(100) NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_vehicles_plate (plate)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS parking_sessions (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    vehicle_id BIGINT UNSIGNED NOT NULL,
    entered_at DATETIME NOT NULL,
    exited_at DATETIME NULL,
    active_session_marker TINYINT
        GENERATED ALWAYS AS (
            CASE WHEN exited_at IS NULL THEN 1 ELSE NULL END
        ) STORED,
    PRIMARY KEY (id),
    UNIQUE KEY uq_one_active_session (vehicle_id, active_session_marker),
    KEY idx_sessions_entered_at (entered_at),
    KEY idx_sessions_vehicle_exit (vehicle_id, exited_at),
    KEY idx_sessions_exited_at (exited_at),
    CONSTRAINT fk_sessions_vehicle
        FOREIGN KEY (vehicle_id) REFERENCES vehicles(id)
        ON UPDATE CASCADE ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS app_settings (
    `key` VARCHAR(100) NOT NULL,
    `value` VARCHAR(255) NOT NULL,
    PRIMARY KEY (`key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
