import FilterTabs from './ui/FilterTabs'

interface Tab {
  key: string;
  label: string;
}

interface TopNavTabsProps {
  tabs: Tab[];
  active: string;
  onChange: (key: string) => void;
}

export default function TopNavTabs({ tabs, active, onChange }: TopNavTabsProps) {
  return (
    <FilterTabs
      items={tabs.map((tab) => ({ id: tab.key, label: tab.label }))}
      activeId={active}
      onChange={onChange}
      variant="underline"
      className="mb-6"
    />
  );
}
