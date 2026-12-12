// A model's id as a person reads it: "claude-opus-5-5" is "Claude Opus 5.5". An
// id of another shape (a deployment's own name) is shown as it is.

export function modelName(id: string): string {
  const match = /^(?:[a-z.]*anthropic\.)?claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?(?:-v\d+(?::\d+)?)?$/.exec(id);
  if (!match) return id;
  const [, family, major, minor] = match;
  return `Claude ${family[0].toUpperCase()}${family.slice(1)} ${minor ? `${major}.${minor}` : major}`;
}
