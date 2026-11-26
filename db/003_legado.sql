-- 003_legado: estado persistente do "sistema legado" SISAG (simulado).
-- Tabelas prefixadas com legado_ para não misturar com o domínio da HealthAtend.AI.
-- Datas sem fuso (o legado é "ingênuo": hora local da rede), como num sistema antigo.

CREATE SEQUENCE IF NOT EXISTS legado_seq_agend START WITH 7001;

CREATE TABLE IF NOT EXISTS legado_agendamentos (
    nr_agend    TEXT PRIMARY KEY,                    -- AG0007001
    nr_cart     TEXT      NOT NULL,
    cd_med      TEXT      NOT NULL,
    dt_hr       TIMESTAMP NOT NULL,
    st          CHAR(1)   NOT NULL DEFAULT 'M',      -- M = marcado, C = cancelado
    nr_prot_cli TEXT,                                -- chave de idempotência do cliente
    criado_em   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Idempotência segura sob concorrência: INSERT ... ON CONFLICT (nr_prot_cli) DO NOTHING
CREATE UNIQUE INDEX IF NOT EXISTS legado_agend_prot_uq ON legado_agendamentos (nr_prot_cli);
-- Um horário de um médico só pode ter UM agendamento ativo (corrida entre pacientes)
CREATE UNIQUE INDEX IF NOT EXISTS legado_agend_slot_uq ON legado_agendamentos (cd_med, dt_hr)
    WHERE st = 'M';
CREATE INDEX IF NOT EXISTS legado_agend_cart_idx ON legado_agendamentos (nr_cart, st);
