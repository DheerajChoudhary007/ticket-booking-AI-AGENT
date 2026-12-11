import { BusFront, Plane, TrainFront } from 'lucide-react';

export const modes = {
  train: { name: 'Train', icon: TrainFront },
  flight: { name: 'Flight', icon: Plane },
  bus: { name: 'Bus', icon: BusFront },
};

export const stages = ['Trip details', 'Choose an option', 'Passenger details', 'Review & confirm', 'Booking complete'];
export const stageIndex = {
  awaiting_selection: 1, collecting_passengers: 2, awaiting_confirmation: 3, booking_pending: 3, booked: 4,
};

export const suggestions = [
  { mode: 'train', label: 'Jaipur to Delhi', prompt: 'Find a train from Jaipur to Delhi tomorrow for two people.' },
  { mode: 'flight', label: 'Mumbai to Delhi', prompt: 'Find a flight from Mumbai to Delhi tomorrow for one person.' },
  { mode: 'bus', label: 'Pune to Mumbai', prompt: 'Find a bus from Pune to Mumbai tomorrow for one person.' },
];

export const money = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 2, minimumFractionDigits: 0 });
const calendar = new Intl.DateTimeFormat('en-IN', { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });

export function formatDate(value) {
  return value ? calendar.format(new Date(value + 'T00:00:00')) : 'Date to be decided';
}

export function formatDuration(minutes) {
  const hours = Math.floor(minutes / 60);
  return [hours && hours + 'h', minutes % 60 && minutes % 60 + 'm'].filter(Boolean).join(' ');
}

export function prettyClass(value) {
  return value.replaceAll('_', ' ').replace(/^ac\b/i, 'AC');
}

export function fromSession({ state }) {
  return {
    session_id: state.session_id,
    workflow_status: state.workflow_status,
    travel_request: state.travel_request,
    results: state.search_results,
    selected_option: state.selected_option,
    booking_summary: state.booking_summary,
    booking_confirmation: state.booking_confirmation,
    error_message: state.error_message,
  };
}

const sessionKey = 'wayfare.session';
const bookingsKey = 'wayfare.bookings';

export function storedSession() {
  try {
    const value = localStorage.getItem(sessionKey);
    return value && /^[a-zA-Z0-9_-]{1,64}$/.test(value) ? value : null;
  } catch {
    return null;
  }
}

export function saveSession(id) {
  try {
    if (id) localStorage.setItem(sessionKey, id);
    else localStorage.removeItem(sessionKey);
  } catch {
    // Continue with the in-memory session when storage is disabled.
  }
}

export function storedBookings() {
  try {
    const value = JSON.parse(localStorage.getItem(bookingsKey) || '[]');
    return Array.isArray(value) ? value.filter((id) => typeof id === 'string' && /^BK[0-9A-F]{12}$/.test(id)) : [];
  } catch {
    return [];
  }
}

export function saveBooking(id) {
  try {
    localStorage.setItem(bookingsKey, JSON.stringify([id, ...storedBookings().filter((entry) => entry !== id)].slice(0, 12)));
  } catch {
    // The booking remains retrievable by ID through the backend.
  }
}
