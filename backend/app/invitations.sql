CREATE TABLE invitations (
 id uuid PRIMARY KEY,
 user_id uuid NOT NULL REFERENCES users,
 title text NOT NULL CHECK (length(title) BETWEEN 1 AND 100),
 description text NOT NULL CHECK (length(description) BETWEEN 1 AND 2000),
 category text NOT NULL CHECK (category IN ('Activity','Social','Club','Academic','Other')),
 location text NOT NULL CHECK (length(location) BETWEEN 1 AND 200),
 starts_at timestamptz NOT NULL,
 link text,
 idempotency_key uuid NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(user_id,idempotency_key)
);
CREATE INDEX invitations_created_idx ON invitations(created_at DESC,id DESC);
