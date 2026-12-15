SET LOCAL lock_timeout = '5s';
ALTER TABLE public.reports ADD COLUMN is_pinned boolean DEFAULT false NOT NULL;
