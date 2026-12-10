-- Dihasilkan oleh backend/acs_schema.py dari models.py (postgres). Jangan diubah manual.

CREATE TABLE acs_devices (
	id SERIAL NOT NULL, 
	device_key VARCHAR(200) NOT NULL, 
	oui VARCHAR(16) NOT NULL, 
	product_class VARCHAR(64) NOT NULL, 
	serial_number VARCHAR(64) NOT NULL, 
	manufacturer VARCHAR(128) NOT NULL, 
	model_name VARCHAR(128), 
	software_version VARCHAR(128), 
	hardware_version VARCHAR(128), 
	data_model VARCHAR(8), 
	conn_req_url VARCHAR(512), 
	last_ip VARCHAR(64), 
	inform_count INTEGER NOT NULL, 
	first_seen_at TIMESTAMP WITHOUT TIME ZONE, 
	last_inform_at TIMESTAMP WITHOUT TIME ZONE, 
	last_boot_at TIMESTAMP WITHOUT TIME ZONE, 
	last_bootstrap_at TIMESTAMP WITHOUT TIME ZONE, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_acs_devices_key UNIQUE (device_key)
);

CREATE INDEX ix_acs_devices_last_inform ON acs_devices (last_inform_at);

CREATE INDEX ix_acs_devices_serial ON acs_devices (serial_number);

CREATE TABLE acs_device_events (
	id SERIAL NOT NULL, 
	device_id INTEGER NOT NULL, 
	code VARCHAR(64) NOT NULL, 
	command_key VARCHAR(64) NOT NULL, 
	detail VARCHAR(256), 
	at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(device_id) REFERENCES acs_devices (id) ON DELETE CASCADE
);

CREATE INDEX ix_acs_events_at ON acs_device_events (at);

CREATE INDEX ix_acs_events_device_at ON acs_device_events (device_id, at);

CREATE TABLE acs_parameters (
	id SERIAL NOT NULL, 
	device_id INTEGER NOT NULL, 
	path VARCHAR(256) NOT NULL, 
	value TEXT NOT NULL, 
	xsd_type VARCHAR(32) NOT NULL, 
	writable BOOLEAN, 
	secret BOOLEAN NOT NULL, 
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_acs_parameters_device_path UNIQUE (device_id, path), 
	FOREIGN KEY(device_id) REFERENCES acs_devices (id) ON DELETE CASCADE
);
