import { supabase } from './supabaseClient'

export function subscribeAccountUpdates(owner, notify) {
  let active = true, timer
  const changed = () => {
    clearTimeout(timer)
    timer = setTimeout(() => { if (active) notify(owner) }, 300)
  }
  const channel = supabase.channel(`account-updates:${owner}`)
    .on('postgres_changes', { event: '*', schema: 'public', table: 'account_updates', filter: `user_id=eq.${owner}` }, changed)
    .subscribe(status => { if (status === 'SUBSCRIBED') changed() })
  return () => { active = false; clearTimeout(timer); void supabase.removeChannel(channel) }
}
