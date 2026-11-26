-- 001_core: memória das conversas, eventos (métricas), tickets e cofre de PII.
-- Idempotente: pode rodar quantas vezes quiser (scripts/migrar.py).

CREATE TABLE IF NOT EXISTS mensagens (
    id          BIGSERIAL PRIMARY KEY,
    conversa_id TEXT        NOT NULL,
    papel       TEXT        NOT NULL CHECK (papel IN ('usuario', 'assistente')),
    texto       TEXT        NOT NULL,  -- SEMPRE mascarado
    criado_em   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS mensagens_conversa_idx ON mensagens (conversa_id, criado_em DESC, id DESC);

CREATE TABLE IF NOT EXISTS eventos (
    id          BIGSERIAL PRIMARY KEY,
    conversa_id TEXT        NOT NULL,
    tipo        TEXT        NOT NULL,
    dados       JSONB       NOT NULL DEFAULT '{}'::jsonb,  -- nunca com dado pessoal
    criado_em   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS eventos_tipo_idx      ON eventos (tipo, criado_em);
CREATE INDEX IF NOT EXISTS eventos_criado_em_idx ON eventos (criado_em);
CREATE INDEX IF NOT EXISTS eventos_conversa_idx  ON eventos (conversa_id);
-- limite de mensagens por visitante (proteção de custo da demo)
CREATE INDEX IF NOT EXISTS eventos_visitante_idx ON eventos ((dados ->> 'visitante'), criado_em)
    WHERE tipo = 'mensagem_recebida';

CREATE TABLE IF NOT EXISTS tickets (
    id          TEXT PRIMARY KEY,
    conversa_id TEXT        NOT NULL,
    motivo      TEXT        NOT NULL,
    prioridade  TEXT        NOT NULL,
    resumo      TEXT        NOT NULL,  -- mascarado
    criado_em   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS tickets_conversa_idx ON tickets (conversa_id);

-- Cofre de PII: token -> valor REAL, cifrado com Fernet (chave em PII_CHAVE, fora do banco).
CREATE TABLE IF NOT EXISTS cofre_pii (
    conversa_id    TEXT        NOT NULL,
    token          TEXT        NOT NULL,  -- ex.: [CPF_1]
    valor_cifrado  BYTEA       NOT NULL,
    criado_em      TIMESTAMPTZ NOT NULL DEFAULT now(),
    expira_em      TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (conversa_id, token)
);
CREATE INDEX IF NOT EXISTS cofre_pii_expira_idx ON cofre_pii (expira_em);

-- Apaga entradas vencidas do cofre; devolve quantas linhas removeu.
-- Uso: SELECT limpar_cofre_expirado();  (pode ir num cron do Supabase / pg_cron)
CREATE OR REPLACE FUNCTION limpar_cofre_expirado() RETURNS INTEGER
LANGUAGE plpgsql AS $$
DECLARE
    n INTEGER;
BEGIN
    DELETE FROM cofre_pii WHERE expira_em <= now();
    GET DIAGNOSTICS n = ROW_COUNT;
    RETURN n;
END;
$$;
