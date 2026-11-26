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

-- Retenção (LGPD): apaga o cofre vencido e mensagens/tickets (já mascarados) mais velhos
-- que `dias` dias. Eventos ficam: não têm dado pessoal e alimentam o painel de métricas.
-- Chamada pelo cron da Vercel (`/api/cron/retencao` -> RepositorioPostgres.aplicar_retencao).
-- Uso: SELECT * FROM aplicar_retencao(30);
CREATE OR REPLACE FUNCTION aplicar_retencao(dias INTEGER DEFAULT 30)
RETURNS TABLE (cofre INTEGER, mensagens INTEGER, tickets INTEGER)
LANGUAGE plpgsql AS $$
DECLARE
    corte TIMESTAMPTZ := now() - make_interval(days => dias);
BEGIN
    cofre := limpar_cofre_expirado();
    DELETE FROM mensagens m WHERE m.criado_em < corte;
    GET DIAGNOSTICS mensagens = ROW_COUNT;
    DELETE FROM tickets t WHERE t.criado_em < corte;
    GET DIAGNOSTICS tickets = ROW_COUNT;
    RETURN NEXT;
END;
$$;

-- Supabase: RLS LIGADO e SEM policies em todas as tabelas. Motivo: o Supabase expõe o schema
-- public pela Data API (PostgREST) para quem tiver a anon key (que é pública por natureza).
-- Com RLS ligado e nenhuma policy, anon/authenticated não leem nem escrevem nada. O backend
-- conecta como DONO das tabelas (DATABASE_URL), e o dono ignora RLS (não usamos FORCE), então
-- nada muda para a aplicação. Idempotente (ENABLE de novo não dá erro).
ALTER TABLE mensagens ENABLE ROW LEVEL SECURITY;
ALTER TABLE eventos   ENABLE ROW LEVEL SECURITY;
ALTER TABLE tickets   ENABLE ROW LEVEL SECURITY;
ALTER TABLE cofre_pii ENABLE ROW LEVEL SECURITY;

-- Funções também são expostas via RPC na Data API: só o dono executa.
REVOKE EXECUTE ON FUNCTION limpar_cofre_expirado() FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION aplicar_retencao(INTEGER) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE EXECUTE ON FUNCTION limpar_cofre_expirado() FROM anon, authenticated;
        REVOKE EXECUTE ON FUNCTION aplicar_retencao(INTEGER) FROM anon, authenticated;
    END IF;
END;
$$;
