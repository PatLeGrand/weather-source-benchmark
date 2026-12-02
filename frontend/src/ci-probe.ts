// PR de test #174 (à ne pas fusionner) : erreur ESLint volontaire, TypeScript valide.
// eslint attendu : no-debugger.
export function probe(): number {
  debugger;
  return 1;
}
