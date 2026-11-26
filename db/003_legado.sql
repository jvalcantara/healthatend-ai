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

-- Idempotência segura sob concorrência:
--   INSERT ... ON CONFLICT (nr_prot_cli) WHERE st = 'M' DO NOTHING
-- UNIQUE PARCIAL: o protocolo só é único entre agendamentos ATIVOS. Um protocolo cujo
-- agendamento foi cancelado pode ser usado de novo (o paciente remarca o mesmo horário na
-- mesma conversa) e gera um agendamento NOVO; antes o legado devolvia o cancelado como
-- "PROTOCOLO JA PROCESSADO", e a Serena confirmava uma consulta que não existia.
DROP INDEX IF EXISTS legado_agend_prot_uq;  -- versão antiga (UNIQUE total)
CREATE UNIQUE INDEX IF NOT EXISTS legado_agend_prot_ativo_uq ON legado_agendamentos (nr_prot_cli)
    WHERE st = 'M';
-- Um horário de um médico só pode ter UM agendamento ativo (corrida entre pacientes)
CREATE UNIQUE INDEX IF NOT EXISTS legado_agend_slot_uq ON legado_agendamentos (cd_med, dt_hr)
    WHERE st = 'M';
CREATE INDEX IF NOT EXISTS legado_agend_cart_idx ON legado_agendamentos (nr_cart, st);

-- Supabase: RLS ligado e SEM policies (bloqueia a Data API com a anon key; o backend conecta
-- como dono e ignora RLS). Ver comentário completo em 001_core.sql.
ALTER TABLE legado_agendamentos ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON SEQUENCE legado_seq_agend FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON SEQUENCE legado_seq_agend FROM anon, authenticated;
    END IF;
END;
$$;
