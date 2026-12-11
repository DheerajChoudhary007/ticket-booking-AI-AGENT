import { ArrowRight, Ticket, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { api } from './api.js';
import { ConfirmedBooking } from './TripDetails.jsx';
import { storedBookings } from './trip.js';

export default function BookingsDialog({ onClose }) {
  const dialog = useRef(null);
  const request = useRef(null);
  const [id, setId] = useState('');
  const [booking, setBooking] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const recent = storedBookings();

  useEffect(() => {
    dialog.current.showModal();
    return () => request.current?.abort();
  }, []);

  async function lookup(value) {
    const normalized = value.trim().toUpperCase();
    if (request.current) return;
    setError('');
    setBooking(null);
    if (!/^BK[0-9A-F]{12}$/.test(normalized)) {
      setError('Enter a booking ID beginning with BK followed by 12 characters.');
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setId(normalized);
    setBusy(true);
    try {
      setBooking(await api.booking(normalized, controller.signal));
    } catch (error) {
      if (!controller.signal.aborted) setError(error.message);
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <dialog ref={dialog} className="booking-dialog" aria-labelledby="bookings-title" onClose={onClose}>
      <div className="dialog-top">
        <span className="icon-square"><Ticket size={20} /></span>
        <button type="button" className="button button-quiet icon-button" aria-label="Close bookings" onClick={() => dialog.current.close()}><X size={20} /></button>
      </div>
      <h2 id="bookings-title">My bookings</h2>
      <p>Look up a simulated ticket with its booking ID.</p>
      <form className="lookup-form" onSubmit={(event) => { event.preventDefault(); lookup(id); }}>
        <label htmlFor="booking-id">Booking ID</label>
        <div><input id="booking-id" value={id} onChange={(event) => setId(event.target.value)} placeholder="BK…" maxLength={14} autoComplete="off" spellCheck={false} /><button className="button button-assist" disabled={busy || !id.trim()}>Find booking <ArrowRight size={16} /></button></div>
      </form>
      {error && <p className="error-inline" role="alert">{error}</p>}
      {busy && <p role="status">Looking up your booking…</p>}
      {booking && <ConfirmedBooking booking={booking} />}
      {!booking && recent.length > 0 && (
        <div className="recent"><h3>Recently confirmed on this browser</h3>{recent.map((key) => <button type="button" className="button button-quiet recent-booking" key={key} onClick={() => lookup(key)} disabled={busy}><Ticket size={15} />{key}<ArrowRight size={15} /></button>)}</div>
      )}
    </dialog>
  );
}
