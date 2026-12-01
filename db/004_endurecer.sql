-- Endurecimento para o Supabase (idempotente).
-- O Supabase dá, por padrão, privilégios em tudo que é criado no schema public aos papéis
-- da Data API (anon = chave pública, authenticated). As tabelas já têm RLS ligado e nenhuma
-- policy, então esses papéis não leem nem escrevem linhas. Aqui tiramos também os próprios
-- privilégios (defesa em profundidade: se um RLS for desligado por engano, continua fechado)
-- e o uso das sequências. O backend conecta como dono e não depende de nada disso.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon')
       AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;
        REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM anon, authenticated;
        ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM anon, authenticated;
        ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM anon, authenticated;
        ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE EXECUTE ON FUNCTIONS FROM anon, authenticated;
    END IF;
END
$$;
