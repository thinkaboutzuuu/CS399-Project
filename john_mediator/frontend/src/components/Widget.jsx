import './Widget.css';

export default function Widget({
  title, action, onMoreDetails, className = '', selected = false, onSelect, children,
}) {
  function handleClick(event) {
    // Leave other controls alone, and don't toggle while text is being highlighted
    const control = event.target.closest('button, a, input, select, textarea');
    if (control && !control.classList.contains('widget__select')) return;
    if (window.getSelection()?.toString()) return;
    onSelect(title);
  }

  const classes = [
    'widget', className, onSelect && 'widget--selectable', selected && 'widget--selected',
  ].filter(Boolean).join(' ');

  return (
    <section className={classes} onClick={onSelect ? handleClick : undefined}>
      <header className="widget__heading">
        <h2 className="widget__title">
          {onSelect ? (
            // Lets keyboard users select the card too
            <button type="button" className="widget__select" aria-pressed={selected}>
              {title}
              <span className="sr-only"> (use as context)</span>
            </button>
          ) : (
            title
          )}
        </h2>
        {action}
      </header>
      {children}
      {onMoreDetails && (
        <button type="button" className="widget__more" onClick={onMoreDetails}>
          More Details
          <span className="sr-only"> about {title}</span>
          <img src="/figma/arrow-right.svg" alt="" />
        </button>
      )}
    </section>
  );
}
