import Widget from './Widget.jsx';
import './StatCard.css';

export default function StatCard({ title, value, caption, onMoreDetails, ...widgetProps }) {
  // Long values such as "15.0% vs 22.0%" use a smaller size so they fit the card
  const long = (value ?? '').length > 9;
  return (
    <Widget title={title} onMoreDetails={onMoreDetails} {...widgetProps}>
      {value && (
        <p className={`stat-card__value${long ? ' stat-card__value--long' : ''}`}>{value}</p>
      )}
      <p className={`stat-card__caption${value ? '' : ' stat-card__caption--empty'}`}>{caption}</p>
    </Widget>
  );
}
