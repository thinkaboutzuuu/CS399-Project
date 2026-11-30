import Widget from './Widget.jsx';
import './StatCard.css';

export default function StatCard({ title, value, caption, onMoreDetails }) {
  return (
    <Widget title={title} onMoreDetails={onMoreDetails}>
      <p className="stat-card__value">{value}</p>
      <p className="stat-card__caption">{caption}</p>
    </Widget>
  );
}
