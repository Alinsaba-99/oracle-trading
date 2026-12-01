-- Run ONLY in the freshly created integration container, by its bootstrap login.
\set ON_ERROR_STOP on
CREATE ROLE oracle_migrator LOGIN PASSWORD :'password';
CREATE ROLE oracle_paper_writer LOGIN PASSWORD :'password';
CREATE ROLE oracle_intel_shadow_writer LOGIN PASSWORD :'password';
CREATE ROLE oracle_reader LOGIN PASSWORD :'password';
CREATE DATABASE :"dbname" OWNER oracle_migrator;
REVOKE ALL ON DATABASE :"dbname" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"dbname" TO oracle_paper_writer, oracle_intel_shadow_writer, oracle_reader;
\connect :dbname
REVOKE ALL ON SCHEMA public FROM PUBLIC;
