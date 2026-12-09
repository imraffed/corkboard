// Corkboard settings. Fill these in from your Supabase project
// (dashboard > Project Settings > API Keys), then commit this file.
//
// Both values are meant to be public: the key only allows what the database rules
// in supabase/schema.sql allow, which is each signed-in person reaching their own boards.
// Never put a secret or service_role key here.
//
// Leave them empty to use the local test server (python3 server.py) instead.
window.CORKBOARD = {
  supabaseUrl: "https://arnqmsjaooeikzihdgqo.supabase.co",   // e.g. "https://abcdefghijklmnop.supabase.co"
  supabaseKey: "sb_publishable_G3QqBaJf6G7ivoPkpvJ6LQ_nh5VkCzI",   // the publishable key (starts with sb_publishable_) or the legacy anon key
};
