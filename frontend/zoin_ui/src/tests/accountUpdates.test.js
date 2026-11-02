// @vitest-environment jsdom
import {afterEach,expect,test,vi} from 'vitest'
import {subscribeAccountUpdates} from '../lib/accountUpdates'
const mocks=vi.hoisted(()=>({channel:vi.fn(),remove:vi.fn(),on:vi.fn(),subscribe:vi.fn()}))
vi.mock('../lib/supabaseClient',()=>({supabase:{channel:mocks.channel,removeChannel:mocks.remove}}))
afterEach(()=>{vi.useRealTimers();vi.clearAllMocks()})
test('filters notifications by owner, coalesces bursts, refreshes on reconnect and cleans up',()=>{
 vi.useFakeTimers();let changed,status
 const channel={on:mocks.on,subscribe:mocks.subscribe}
 mocks.channel.mockReturnValue(channel);mocks.on.mockImplementation((_event,filter,cb)=>{expect(filter.filter).toBe('user_id=eq.owner');changed=cb;return channel});mocks.subscribe.mockImplementation(cb=>{status=cb;return channel})
 const notify=vi.fn(),stop=subscribeAccountUpdates('owner',notify)
 status('SUBSCRIBED');changed();changed();vi.advanceTimersByTime(300);expect(notify).toHaveBeenCalledTimes(1)
 status('SUBSCRIBED');vi.advanceTimersByTime(300);expect(notify).toHaveBeenCalledTimes(2)
 changed();stop();vi.advanceTimersByTime(1000);expect(notify).toHaveBeenCalledTimes(2);expect(mocks.remove).toHaveBeenCalledWith(channel)
})
