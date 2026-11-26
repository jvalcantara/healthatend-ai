-- 002_rag.sql: base de conhecimento (RAG) do manual do beneficiário.
-- Dono: agente CONTEXTO. Idempotente (pode rodar de novo sem erro).
--
-- Decisão: UMA tabela para todos os embedders, com o nome do embedder em cada linha
-- (`embedder` = ex. 'hash-v2-384', 'voyage-4-lite-1024') e coluna `embedding vector` SEM
-- dimensão fixa. Cada espaço vetorial ganha seu próprio índice HNSW PARCIAL com cast para a
-- dimensão certa (padrão documentado do pgvector para dimensões mistas). Vantagens:
--   * trocar de embedder (hash -> voyage) é reingerir com outro nome, sem migração de schema;
--   * dá para manter os dois lado a lado e comparar no mesmo banco (A/B de retrieval);
--   * a busca lexical (tsvector) é compartilhada pela mesma linha.
-- Custo: a consulta precisa repetir o filtro `embedder = '<nome>'` e o cast
-- `embedding::vector(N)` LITERAIS para o planner usar o índice parcial (ver app/context/rag.py).

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS rag_chunks (
    embedder       text        NOT NULL,          -- espaço vetorial: nome + dimensão
    id             text        NOT NULL,          -- id estável do chunk: manual#3-carencias#0
    secao          text        NOT NULL,          -- "3. Carências"
    numero         text        NOT NULL DEFAULT '',  -- "3", "2.1"
    cabecalho      text        NOT NULL DEFAULT '',  -- "2. Planos disponíveis > 2.1 Plano Essencial"
    texto          text        NOT NULL,          -- texto original (vai para o LLM)
    texto_busca    text        NOT NULL,          -- normalizado sem acento + cabeçalho (lexical)
    tsv            tsvector GENERATED ALWAYS AS (to_tsvector('portuguese', texto_busca)) STORED,
    embedding      vector      NOT NULL,
    hash_conteudo  text        NOT NULL,          -- detecta mudança para upsert idempotente
    atualizado_em  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (embedder, id)
);

-- Lexical: GIN no tsvector (config 'portuguese': stemming Snowball + stopwords PT).
CREATE INDEX IF NOT EXISTS rag_chunks_tsv_idx ON rag_chunks USING gin (tsv);

-- Vetorial: HNSW (melhor recall/latência que ivfflat e não precisa de "treino" com dados;
-- ivfflat exige criar o índice depois de popular). Distância cosseno.
CREATE INDEX IF NOT EXISTS rag_chunks_hnsw_hash_v2_384
    ON rag_chunks USING hnsw ((embedding::vector(384)) vector_cosine_ops)
    WHERE embedder = 'hash-v2-384';

CREATE INDEX IF NOT EXISTS rag_chunks_hnsw_voyage_4_lite_1024
    ON rag_chunks USING hnsw ((embedding::vector(1024)) vector_cosine_ops)
    WHERE embedder = 'voyage-4-lite-1024';

-- Supabase (adicionado pelo INFRA): RLS ligado e SEM policies, como em todas as tabelas.
-- Bloqueia a Data API (anon key pública); o backend conecta como dono e ignora RLS.
ALTER TABLE rag_chunks ENABLE ROW LEVEL SECURITY;
