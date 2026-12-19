import './coverage.css';

export function CoverageControls({ delay, inventory, setDelay, setInventory }: {
  delay: number; inventory: number; setDelay: (n: number) => void; setInventory: (n: number) => void;
}) {
  return <div className="coverage-controls">
    <label className="research-field">不计入的应收 · {delay}%
      <input type="range" min="0" max="100" value={delay} onChange={e => setDelay(e.currentTarget.valueAsNumber)} /></label>
    <label className="research-field">不计入的存货 · {inventory}%
      <input type="range" min="0" max="100" value={inventory} onChange={e => setInventory(e.currentTarget.valueAsNumber)} /></label>
  </div>;
}
