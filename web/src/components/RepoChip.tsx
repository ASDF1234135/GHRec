export function RepoChip({ name, onRemove }: { name: string; onRemove: (name: string) => void }) {
  return (
    <li className="chip">
      <span>{name}</span>
      <button type="button" aria-label={`移除 ${name}`} onClick={() => onRemove(name)}>
        ×
      </button>
    </li>
  );
}
