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
	profile_key VARCHAR(64), 
	profile_version INTEGER, 
	profile_status VARCHAR(24), 
	mac_address VARCHAR(17), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_acs_devices_key UNIQUE (device_key)
);

CREATE INDEX ix_acs_devices_last_inform ON acs_devices (last_inform_at);

CREATE INDEX ix_acs_devices_mac ON acs_devices (mac_address);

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

CREATE TABLE acs_device_state (
	id SERIAL NOT NULL, 
	device_id INTEGER NOT NULL, 
	domain VARCHAR(48) NOT NULL, 
	raw_path VARCHAR(256) NOT NULL, 
	raw_value TEXT NOT NULL, 
	value TEXT, 
	unit VARCHAR(16) NOT NULL, 
	encoding VARCHAR(24) NOT NULL, 
	valid BOOLEAN NOT NULL, 
	note VARCHAR(128), 
	profile_key VARCHAR(64), 
	profile_version INTEGER, 
	updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_acs_device_state_domain UNIQUE (device_id, domain), 
	FOREIGN KEY(device_id) REFERENCES acs_devices (id) ON DELETE CASCADE
);

CREATE TABLE acs_tasks (
	id SERIAL NOT NULL, 
	device_key VARCHAR(200) NOT NULL, 
	rpc VARCHAR(40) NOT NULL, 
	payload TEXT NOT NULL, 
	payload_encrypted BOOLEAN NOT NULL, 
	status VARCHAR(24) NOT NULL, 
	priority INTEGER NOT NULL, 
	idempotency_key VARCHAR(100), 
	attempts INTEGER NOT NULL, 
	max_attempts INTEGER NOT NULL, 
	not_before TIMESTAMP WITHOUT TIME ZONE, 
	expires_at TIMESTAMP WITHOUT TIME ZONE, 
	created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	claimed_at TIMESTAMP WITHOUT TIME ZONE, 
	finished_at TIMESTAMP WITHOUT TIME ZONE, 
	result TEXT, 
	fault_code INTEGER, 
	fault_string VARCHAR(256), 
	created_by VARCHAR(100), 
	PRIMARY KEY (id), 
	CONSTRAINT uq_acs_tasks_idempotency UNIQUE (idempotency_key)
);

CREATE INDEX ix_acs_tasks_device_status ON acs_tasks (device_key, status, priority);

CREATE INDEX ix_acs_tasks_status_expires ON acs_tasks (status, expires_at);

CREATE TABLE acs_task_attempts (
	id SERIAL NOT NULL, 
	task_id INTEGER NOT NULL, 
	started_at TIMESTAMP WITHOUT TIME ZONE NOT NULL, 
	ended_at TIMESTAMP WITHOUT TIME ZONE, 
	outcome VARCHAR(24), 
	detail VARCHAR(256), 
	PRIMARY KEY (id), 
	FOREIGN KEY(task_id) REFERENCES acs_tasks (id) ON DELETE CASCADE
);

CREATE INDEX ix_acs_task_attempts_task ON acs_task_attempts (task_id);
