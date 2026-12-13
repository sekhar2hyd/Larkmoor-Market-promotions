import { createClient } from "../utils/supabase/server";

export default async function Page() {
  const supabase = await createClient();
  const {
    data: { user },
  } = await supabase.auth.getUser();

  return (
    <main>
      <h1>Supabase session</h1>
      {user ? (
        <p>Signed in as {user.email}</p>
      ) : (
        <p>No active Supabase session.</p>
      )}
    </main>
  );
}
