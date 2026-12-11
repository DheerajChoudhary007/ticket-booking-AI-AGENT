import { ArrowRight, CalendarDays, Check, CircleCheck, Clock3, Copy, MapPin, Route, Ticket, UsersRound } from 'lucide-react';
import { useEffect, useState } from 'react';
import { formatDate, formatDuration, modes, money, prettyClass, stageIndex, stages } from './trip.js';

export function TripOverview({ trip }) {
  const request = trip?.travel_request;
  const current = stageIndex[trip?.workflow_status] ?? 0;
  const Mode = modes[request?.transport_mode]?.icon ?? Route;
  return (
    <aside className="overview surface" aria-labelledby="overview-title">
      <div className="overview-heading">
        <span className="icon-square overview-icon"><Ticket size={19} /></span>
        <div><h3 id="overview-title">Trip overview</h3><p>Details from your conversation</p></div>
      </div>
      {request?.origin || request?.destination ? (
        <div className="route-panel">
          <div className="route-title"><Mode size={16} />{request.origin || 'Origin'}<ArrowRight size={13} />{request.destination || 'Destination'}</div>
          <div className="route-info"><CalendarDays size={14} />{formatDate(request.travel_date)}</div>
          {request.passenger_count && <div className="route-info"><UsersRound size={14} />{request.passenger_count} {request.passenger_count === 1 ? 'traveller' : 'travellers'}</div>}
        </div>
      ) : (
        <div className="overview-empty">
          <MapPin size={17} />
          <p>Your route, date and travellers will appear here as you chat.</p>
        </div>
      )}
      <ol className="steps" aria-label="Booking progress">
        {stages.map((stage, index) => {
          const complete = index < current || trip?.workflow_status === 'booked';
          return (
            <li key={stage} className={complete ? 'complete' : index === current ? 'current' : ''} aria-current={index === current ? 'step' : undefined}>
              <span className="step-dot">{complete ? <Check size={13} /> : <span />}</span>{stage}
            </li>
          );
        })}
      </ol>
    </aside>
  );
}

function Itinerary({ option }) {
  return (
    <div className="itinerary">
      <div><strong>{option.departure_time.slice(0, 5)}</strong><span>{option.origin}</span></div>
      <div className="itinerary-line"><span>{formatDuration(option.duration_minutes)}</span><i /></div>
      <div><strong>{option.arrival_time.slice(0, 5)}{option.arrival_day_offset > 0 && <sup>+{option.arrival_day_offset}d</sup>}</strong><span>{option.destination}</span></div>
    </div>
  );
}

export function SelectedTrip({ option }) {
  return (
    <section className="ticket-panel" aria-label="Selected trip">
      <div className="result-heading"><h4>{option.service_name}</h4><span className="pill">Selected</span></div>
      <p className="ticket-service">{formatDate(option.travel_date)} · {prettyClass(option.travel_class)}</p>
      <Itinerary option={option} />
    </section>
  );
}

export function Options({ results, onSelect, disabled }) {
  return (
    <section className="results" aria-label="Available travel options">
      <div className="result-heading"><h4>Available options</h4><span>{results.length} found</span></div>
      {results.map((option) => {
        const Mode = modes[option.mode]?.icon ?? Route;
        return (
          <article className="option-card" key={option.option_id}>
            <div className="option-heading">
              <span className="icon-square"><Mode size={17} /></span>
              <div><h5>{option.service_name}</h5><p>{prettyClass(option.travel_class)} · {formatDate(option.travel_date)}</p></div>
              {option.seats_available > 0 && option.seats_available <= 3 && <span className="pill scarcity"><Ticket size={12} />{option.seats_available} left</span>}
            </div>
            <Itinerary option={option} />
            <div className="option-footer">
              <div><strong>{money.format(option.total_fare ?? option.fare_per_passenger)}</strong><small>{option.total_fare ? ' total' : ' per traveller'}</small></div>
              <button className="button button-assist" disabled={disabled} onClick={() => onSelect(option.option_id)} aria-label={'Select ' + option.service_name + ', ' + prettyClass(option.travel_class) + ' at ' + option.departure_time.slice(0, 5)}>Select <ArrowRight size={15} /></button>
            </div>
          </article>
        );
      })}
    </section>
  );
}

export function BookingReview({ summary, pending, onAction, disabled }) {
  return (
    <section className="ticket-panel" aria-label="Booking review">
      <div className="result-heading"><h4>{pending ? 'Confirmation pending' : 'Review your booking'}</h4><span className="pill">{pending ? <Clock3 size={13} /> : <Ticket size={13} />} Simulated booking</span></div>
      <p className="ticket-service">{summary.option.service_name} · {formatDate(summary.option.travel_date)}</p>
      <Itinerary option={summary.option} />
      <ul className="passenger-list">{summary.passengers.map((passenger, i) => <li key={i}>{passenger.name}, {passenger.age}</li>)}</ul>
      <div className="ticket-total"><span>Total fare</span><strong>{money.format(summary.total_fare)}</strong></div>
      {pending ? (
        <div className="ticket-actions"><button className="button button-assist" disabled={disabled} onClick={() => onAction('Retry booking')}>Check & retry booking <ArrowRight size={16} /></button></div>
      ) : (
        <div className="ticket-actions">
          <button className="button button-primary" disabled={disabled} onClick={() => onAction('Confirm booking')}>Confirm booking <ArrowRight size={16} /></button>
          <button className="button button-quiet" disabled={disabled} onClick={() => onAction('Change passengers')}>Edit passengers</button>
          <button className="button button-quiet" disabled={disabled} onClick={() => onAction('Decline booking')}>Decline</button>
        </div>
      )}
    </section>
  );
}

export function CopyButton({ value, children }) {
  const [status, setStatus] = useState('');
  useEffect(() => {
    if (!status) return;
    const timer = setTimeout(() => setStatus(''), 2500);
    return () => clearTimeout(timer);
  }, [status]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setStatus('Copied');
    } catch {
      setStatus('Copy unavailable');
    }
  }

  return <button type="button" className="button button-quiet copy-button" onClick={copy}><Copy size={14} /><span aria-live="polite">{status || children}</span></button>;
}

export function ConfirmedBooking({ booking }) {
  return (
    <article className="ticket-panel confirmation" aria-label="Confirmed booking">
      <div className="confirmation-heading"><span className="icon-square"><CircleCheck size={21} /></span><div><h4>Booking confirmed</h4><p>Simulated ticket</p></div></div>
      <p className="ticket-service">{booking.option.service_name} · {formatDate(booking.option.travel_date)}</p>
      <Itinerary option={booking.option} />
      <dl className="booking-facts">
        <div><dt>Reference</dt><dd>{booking.booking_reference}</dd></div>
        <div><dt>Booking ID</dt><dd>{booking.booking_id}</dd></div>
        <div><dt>Total fare</dt><dd>{money.format(booking.total_fare)}</dd></div>
      </dl>
      <ul className="passenger-list">{booking.passengers.map((passenger, i) => <li key={i}>{passenger.name}, {passenger.age}</li>)}</ul>
      <CopyButton value={booking.booking_id}>Copy booking ID</CopyButton>
    </article>
  );
}
