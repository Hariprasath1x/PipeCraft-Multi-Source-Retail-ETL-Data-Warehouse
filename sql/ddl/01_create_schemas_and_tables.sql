-- PipeCraft Retail Data Warehouse DDL
-- Schemas: staging, warehouse, metadata

CREATE SCHEMA IF NOT EXISTS staging;
CREATE SCHEMA IF NOT EXISTS warehouse;
CREATE SCHEMA IF NOT EXISTS metadata;

-- ============================================================================
-- METADATA TABLES (Observability & Incremental Watermarks)
-- ============================================================================

CREATE TABLE IF NOT EXISTS metadata.etl_pipeline_runs (
    run_id            BIGSERIAL PRIMARY KEY,
    pipeline_name     VARCHAR(100) NOT NULL,
    run_mode          VARCHAR(32)  NOT NULL,
    started_at        TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    finished_at       TIMESTAMPTZ,
    status            VARCHAR(32)  NOT NULL,
    records_extracted INTEGER      NOT NULL DEFAULT 0,
    records_loaded    INTEGER      NOT NULL DEFAULT 0,
    records_rejected  INTEGER      NOT NULL DEFAULT 0,
    error_message     TEXT
);

CREATE TABLE IF NOT EXISTS metadata.etl_watermarks (
    pipeline_name     VARCHAR(100) PRIMARY KEY,
    last_watermark_ts TIMESTAMPTZ  NOT NULL,
    updated_at        TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

-- ============================================================================
-- STAGING TABLES (Batch Landing Layer)
-- ============================================================================

CREATE TABLE IF NOT EXISTS staging.stg_products (
    product_id          INTEGER        NOT NULL,
    title               VARCHAR(255)   NOT NULL,
    category            VARCHAR(100)   NOT NULL,
    brand               VARCHAR(100)   NOT NULL,
    sku                 VARCHAR(100),
    unit_price          NUMERIC(12, 2) NOT NULL,
    discount_percentage NUMERIC(5, 2)  NOT NULL DEFAULT 0,
    rating              NUMERIC(3, 2),
    stock               INTEGER        NOT NULL DEFAULT 0,
    availability_status VARCHAR(64),
    source_created_at   TIMESTAMPTZ,
    source_updated_at   TIMESTAMPTZ,
    staged_at           TIMESTAMPTZ    NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS staging.stg_customers (
    customer_id VARCHAR(64)  NOT NULL,
    full_name   VARCHAR(255) NOT NULL,
    email       VARCHAR(255) NOT NULL,
    city        VARCHAR(100),
    country     VARCHAR(100),
    segment     VARCHAR(64),
    signup_date DATE,
    staged_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS staging.stg_orders (
    order_id        VARCHAR(64)    NOT NULL,
    order_item_id   INTEGER        NOT NULL,
    customer_id     VARCHAR(64)    NOT NULL,
    product_id      INTEGER        NOT NULL,
    order_date      DATE           NOT NULL,
    quantity        INTEGER        NOT NULL,
    unit_price      NUMERIC(12, 2) NOT NULL,
    discount_amount NUMERIC(12, 2) NOT NULL DEFAULT 0,
    net_amount      NUMERIC(12, 2) NOT NULL,
    order_status    VARCHAR(32)    NOT NULL,
    updated_at      TIMESTAMPTZ    NOT NULL DEFAULT NOW(),
    staged_at       TIMESTAMPTZ    NOT NULL DEFAULT NOW()
);

-- ============================================================================
-- WAREHOUSE TABLES (Star Schema)
-- ============================================================================

CREATE TABLE IF NOT EXISTS warehouse.dim_products (
    product_key         SERIAL PRIMARY KEY,
    product_id          INTEGER        NOT NULL UNIQUE,
    title               VARCHAR(255)   NOT NULL,
    category            VARCHAR(100)   NOT NULL,
    brand               VARCHAR(100)   NOT NULL,
    sku                 VARCHAR(100),
    unit_price          NUMERIC(12, 2) NOT NULL CHECK (unit_price >= 0),
    discount_percentage NUMERIC(5, 2)  NOT NULL DEFAULT 0 CHECK (discount_percentage >= 0),
    rating              NUMERIC(3, 2),
    stock               INTEGER        NOT NULL DEFAULT 0 CHECK (stock >= 0),
    availability_status VARCHAR(64),
    source_created_at   TIMESTAMPTZ,
    source_updated_at   TIMESTAMPTZ,
    loaded_at           TIMESTAMPTZ    NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ    NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS warehouse.dim_customers (
    customer_key SERIAL PRIMARY KEY,
    customer_id  VARCHAR(64)  NOT NULL UNIQUE,
    full_name    VARCHAR(255) NOT NULL,
    email        VARCHAR(255) NOT NULL,
    city         VARCHAR(100),
    country      VARCHAR(100),
    segment      VARCHAR(64),
    signup_date  DATE,
    loaded_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS warehouse.fact_sales (
    sales_key       SERIAL PRIMARY KEY,
    order_id        VARCHAR(64)    NOT NULL,
    order_item_id   INTEGER        NOT NULL,
    product_key     INTEGER        NOT NULL REFERENCES warehouse.dim_products(product_key),
    customer_key    INTEGER        NOT NULL REFERENCES warehouse.dim_customers(customer_key),
    order_date      DATE           NOT NULL,
    quantity        INTEGER        NOT NULL CHECK (quantity > 0),
    unit_price      NUMERIC(12, 2) NOT NULL CHECK (unit_price >= 0),
    discount_amount NUMERIC(12, 2) NOT NULL DEFAULT 0 CHECK (discount_amount >= 0),
    net_amount      NUMERIC(12, 2) NOT NULL CHECK (net_amount >= 0),
    order_status    VARCHAR(32)    NOT NULL,
    loaded_at       TIMESTAMPTZ    NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ    NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_fact_sales_order_item UNIQUE (order_id, order_item_id)
);

CREATE INDEX IF NOT EXISTS idx_fact_sales_order_date
    ON warehouse.fact_sales (order_date);

CREATE INDEX IF NOT EXISTS idx_fact_sales_product_key
    ON warehouse.fact_sales (product_key);

CREATE INDEX IF NOT EXISTS idx_fact_sales_customer_key
    ON warehouse.fact_sales (customer_key);
