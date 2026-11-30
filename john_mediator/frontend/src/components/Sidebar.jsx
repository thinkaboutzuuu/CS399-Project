import { useState } from 'react';
import './Sidebar.css';

const NAV_ITEMS = [
  { id: 'dashboard', label: 'Dashboard', icon: 'dashboard' },
  { id: 'patients', label: 'Patients', icon: 'patients', chevron: true },
  { id: 'analyses', label: 'Previous Analyses', icon: 'analyses' },
  { id: 'statistics', label: 'LTC Statistics', icon: 'statistics' },
];

function SidebarItem({ icon, label, chevron, active, danger, onClick }) {
  return (
    <button
      type="button"
      className={`sidebar__item${danger ? ' sidebar__item--danger' : ''}`}
      aria-current={active ? 'page' : undefined}
      title={label}
      onClick={onClick}
    >
      <span className="sidebar__icon">
        <img src={`/figma/${icon}.svg`} alt="" />
      </span>
      <span className="sidebar__label">{label}</span>
      {chevron && <img className="sidebar__chevron" src="/figma/chevron-closed.svg" alt="" />}
    </button>
  );
}

export default function Sidebar({ user, activeId, onNavigate, onSearch, onLogout }) {
  const [collapsed, setCollapsed] = useState(false);

  return (
    <aside className={`sidebar${collapsed ? ' sidebar--collapsed' : ''}`}>
      <div className="sidebar__brand">
        <img src="/figma/logo.svg" alt="" />
        <span className="sidebar__brand-name">LTC Dashboard</span>
      </div>

      <label className="sidebar__search">
        <img src="/figma/search.svg" alt="" />
        <input
          type="search"
          placeholder="Search"
          aria-label="Search"
          onChange={(e) => onSearch?.(e.target.value)}
        />
      </label>

      <nav className="sidebar__nav" aria-label="Main">
        {NAV_ITEMS.map(({ id, ...item }) => (
          <SidebarItem
            key={id}
            {...item}
            active={id === activeId}
            onClick={() => onNavigate?.(id)}
          />
        ))}
      </nav>

      <div className="sidebar__footer">
        <div className="sidebar__user">
          <span className="sidebar__avatar">
            <img src="/figma/avatar.png" alt="" />
          </span>
          <div className="sidebar__user-info">
            <span className="sidebar__user-name">{user.name}</span>
            <span className="sidebar__tag">{user.role}</span>
          </div>
        </div>
        <SidebarItem icon="settings" label="Settings" onClick={() => onNavigate?.('settings')} />
        <SidebarItem icon="logout" label="Log out" danger onClick={onLogout} />
      </div>

      <button
        type="button"
        className="sidebar__collapse"
        aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
        aria-expanded={!collapsed}
        onClick={() => setCollapsed((c) => !c)}
      >
        <img src="/figma/collapse.svg" alt="" />
      </button>
    </aside>
  );
}
