import {
  ArrowDown, ArrowRight, ArrowUp, CircleAlert, Compass, MapPin, Plus, RotateCcw, Sparkles, Ticket,
} from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { api } from './api.js';
import BookingsDialog from './BookingsDialog.jsx';
import { BookingReview, ConfirmedBooking, CopyButton, Options, SelectedTrip, TripOverview } from './TripDetails.jsx';
import { fromSession, modes, saveBooking, saveSession, storedSession, suggestions } from './trip.js';

const hello = 'Hi! Where would you like to go? Share your route, travel date and how many people are coming along.';
const resumed = {
  collecting_info: 'Welcome back. Tell me the remaining trip details to continue.',
  awaiting_selection: 'Welcome back. Choose an option to continue.',
  collecting_passengers: 'Welcome back. Send the remaining mock names and ages, for example “Alex Demo, 30”.',
  awaiting_confirmation: 'Welcome back. Your booking review is ready.',
  booking_pending: 'Welcome back. Your booking is awaiting a provider result.',
  booked: 'Welcome back. Your booking is confirmed.',
  no_results: 'The previous search found no options. Change your trip details or search again.',
  search_failed: 'The previous search was interrupted. You can search again.',
};

function newSessionId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, '0')).join('');
}

function AgentMark({ small = false }) {
  return <span className={'agent-mark' + (small ? ' agent-mark-small' : '')}><Sparkles size={small ? 15 : 21} strokeWidth={1.7} /></span>;
}

function recordConfirmation(value) {
  if (value.booking_confirmation) saveBooking(value.booking_confirmation.booking_id);
}

export default function App() {
  const [sessionId, setSessionId] = useState(storedSession);
  const [trip, setTrip] = useState(null);
  const [messages, setMessages] = useState([]);
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(() => storedSession() ? 'restore' : '');
  const [error, setError] = useState('');
  const [needsRefresh, setNeedsRefresh] = useState(false);
  const [bookingsOpen, setBookingsOpen] = useState(false);
  const composer = useRef(null);
  const thread = useRef(null);
  const latest = useRef(null);
  const active = useRef(null);
  const nextMessage = useRef(0);

  function append(role, text) {
    const id = nextMessage.current++;
    setMessages((items) => [...items, { id, role, text }]);
  }

  async function restore(id, controller) {
    try {
      const value = fromSession(await api.session(id, controller.signal));
      setTrip(value);
      recordConfirmation(value);
      setNeedsRefresh(false);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error.status === 404) {
        setTrip(null);
        setNeedsRefresh(false);
      } else {
        setError(error.message);
        setNeedsRefresh(true);
      }
    } finally {
      if (!controller.signal.aborted) {
        active.current = null;
        setBusy('');
      }
    }
  }

  useEffect(() => {
    const id = storedSession();
    if (!id) return;
    const controller = new AbortController();
    active.current = controller;
    void restore(id, controller);
    return () => {
      controller.abort();
      active.current?.abort();
    };
  }, []);

  useEffect(() => {
    if (!thread.current || !latest.current) return;
    const top = latest.current.offsetTop - 14;
    thread.current.scrollTo({ top, behavior: 'instant' });
  }, [messages, trip, busy]);

  async function send(message, fromComposer = false) {
    const value = message.trim();
    if (!value || active.current || needsRefresh) return;
    const id = sessionId || newSessionId();
    const controller = new AbortController();
    active.current = controller;
    setSessionId(id);
    saveSession(id);
    setBusy('send');
    setError('');
    if (fromComposer) setDraft('');
    append('user', value);
    try {
      const response = await api.chat(id, value, controller.signal);
      setTrip(response);
      recordConfirmation(response);
      const reply = response.results?.length ? response.message.split('\n')[0] : response.message;
      append('assistant', reply);
    } catch (error) {
      if (controller.signal.aborted) return;
      setError(error.message);
      if (fromComposer) setDraft((current) => current || value);
      if (!error.status || error.status === 409 || trip?.booking_summary) setNeedsRefresh(true);
    } finally {
      if (!controller.signal.aborted) {
        active.current = null;
        setBusy('');
      }
    }
  }

  function refresh() {
    if (!sessionId || active.current) return;
    const controller = new AbortController();
    active.current = controller;
    setBusy('restore');
    setError('');
    void restore(sessionId, controller);
  }

  function startNewTrip() {
    if (active.current) return;
    if ((messages.length || trip) && !window.confirm('Start a new trip? You can still find confirmed tickets under My bookings.')) return;
    saveSession(null);
    setSessionId(null);
    setTrip(null);
    setMessages([]);
    setDraft('');
    setError('');
    setNeedsRefresh(false);
    composer.current?.focus();
  }

  function fillSuggestion(prompt) {
    setDraft(prompt);
    composer.current?.focus();
  }

  const status = trip?.workflow_status;
  const disabled = Boolean(busy) || needsRefresh;
  const showingSuggestions = !trip && !messages.length && busy !== 'restore';
  const intro = status ? trip.error_message || resumed[status] || 'Welcome back. You can continue planning your trip.' : hello;
  const showSearchRetry = status === 'search_failed' || status === 'no_results';

  return (
    <>
      <a href="#planner" className="skip-link">Skip to trip planner</a>
      <header className="site-header">
        <div className="page-shell header-inner">
          <a className="brand" href="#" aria-label="Wayfare home"><span className="brand-mark"><Compass size={21} strokeWidth={1.8} /></span>wayfare<span>.</span></a>
          <nav className="site-nav" aria-label="Main navigation">
            <a href="#planner">Plan a trip</a>
            <button className="button button-outline bookings-link" onClick={() => setBookingsOpen(true)}><Ticket size={17} /> My bookings</button>
          </nav>
        </div>
      </header>

      <main className="page-shell">
        <section className="hero" aria-labelledby="hero-title">
          <div className="hero-content">
            <span className="eyebrow"><Sparkles size={15} /> AI TRAVEL PLANNER</span>
            <h1 id="hero-title">The journey<br /><em>starts here.</em></h1>
            <p>Find trains, buses and flights across India.<br className="hero-break" /> Tell your travel assistant where you want to go.</p>
            <a className="button hero-cta" href="#planner">Start planning <ArrowRight size={17} /></a>
          </div>
          <div className="hero-visual">
            <img src={import.meta.env.BASE_URL + 'rail-journey.jpg'} alt="Blue passenger train crossing a stone viaduct above a river" fetchPriority="high" width="1440" height="810" />
            <span className="hero-caption"><MapPin size={14} /> Across India</span>
          </div>
        </section>

        <section id="planner" className="planner" aria-labelledby="planner-title">
          <div className="section-heading">
            <div><h2 id="planner-title">Plan your trip</h2><p>Describe your journey and we’ll find your options.</p></div>
            <button className="button button-outline new-trip" onClick={startNewTrip} disabled={Boolean(busy)}><Plus size={17} /> New trip</button>
          </div>

          <div className="planner-grid">
            <section className="chat surface" aria-labelledby="assistant-title">
              <div className="chat-header">
                <AgentMark />
                <div><h3 id="assistant-title">Travel assistant</h3><p>Plan and book by chat</p></div>
                <span className="chat-modes" aria-label="Trains, flights and buses">{Object.entries(modes).map(([key, { icon: Icon }]) => <Icon key={key} size={17} />)}</span>
              </div>

              <div className="thread" ref={thread} tabIndex={0} aria-label="Conversation">
                <div role="log" aria-label="Messages">
                  <div className="chat-line assistant-line" ref={!messages.length ? latest : null}>
                    <AgentMark small />
                    <p className="bubble">{messages.length ? hello : intro}</p>
                  </div>
                  {messages.map(({ id, role, text }, index) => (
                    <div key={id} className={'chat-line ' + role + '-line animate-in'} ref={index === messages.length - 1 ? latest : null}>
                      {role === 'assistant' && <AgentMark small />}
                      <p className="bubble"><span className="sr-only">{role === 'user' ? 'You: ' : 'Assistant: '}</span>{text}</p>
                    </div>
                  ))}
                </div>

                {showingSuggestions && (
                  <div className="suggestions" aria-label="Example trip prompts">
                    {suggestions.map(({ mode, label, prompt }) => {
                      const Icon = modes[mode].icon;
                      return <button className="suggestion" key={label} onClick={() => fillSuggestion(prompt)} aria-label={prompt}><Icon size={16} />{label}<ArrowRight size={13} className="suggestion-arrow" /></button>;
                    })}
                  </div>
                )}
                {status === 'awaiting_selection' && trip.results?.length > 0 && <Options results={trip.results} disabled={disabled} onSelect={(optionId) => send('Select ' + optionId)} />}
                {status === 'collecting_passengers' && trip.selected_option && <SelectedTrip option={trip.selected_option} />}
                {(status === 'awaiting_confirmation' || status === 'booking_pending') && trip.booking_summary && <BookingReview summary={trip.booking_summary} pending={status === 'booking_pending'} onAction={send} disabled={disabled} />}
                {status === 'booked' && trip.booking_confirmation && <ConfirmedBooking booking={trip.booking_confirmation} />}
                {showSearchRetry && <button type="button" className="button button-assist retry-search" disabled={disabled} onClick={() => send('Search again')}><RotateCcw size={15} /> Search again</button>}
                {busy && <div className="activity" role="status"><span /><span /><span />{busy === 'restore' ? 'Loading trip…' : 'Working on your request…'}</div>}
              </div>

              {error && <div className="chat-error"><CircleAlert size={17} /><span role="alert">{error}</span>{needsRefresh && <button className="button button-quiet" onClick={refresh} disabled={Boolean(busy)}>Refresh trip</button>}</div>}
              <form className="composer-wrap" onSubmit={(event) => { event.preventDefault(); void send(draft, true); }}>
                <label className="sr-only" htmlFor="trip-prompt">Message your travel assistant</label>
                <div className="composer">
                  <textarea id="trip-prompt" ref={composer} rows="1" maxLength={2000} value={draft} onChange={(event) => setDraft(event.target.value)} placeholder={status === 'collecting_passengers' ? 'Enter mock names and ages…' : 'Where are you travelling to?'} onKeyDown={(event) => {
                    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                      event.preventDefault();
                      void send(draft, true);
                    }
                  }} />
                  <button className="send-button" type="submit" disabled={disabled || !draft.trim()} aria-label="Send message"><ArrowUp size={20} /></button>
                </div>
                <div className="composer-hint"><span>Use mock passenger details only.</span>{sessionId && <CopyButton value={sessionId}>Copy session ID</CopyButton>}</div>
              </form>
            </section>

            <TripOverview trip={trip} />
          </div>
        </section>
      </main>

      <footer className="site-footer page-shell"><span className="footer-brand"><Compass size={16} /> Wayfare</span><span>Demo inventory and bookings</span><a href="#planner">Trip planner <ArrowDown size={13} /></a></footer>
      {bookingsOpen && <BookingsDialog onClose={() => setBookingsOpen(false)} />}
    </>
  );
}
