SET LOCAL lock_timeout = '5s';
ALTER TABLE public.reports ADD COLUMN note character varying(500);
