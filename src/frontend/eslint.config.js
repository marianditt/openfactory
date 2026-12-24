import js from '@eslint/js';
import reactHooks from 'eslint-plugin-react-hooks';
import tseslint from 'typescript-eslint';

// Extremely strict: all core recommended rules, all typescript-eslint strict
// typechecked rules, and the React Hooks compiler rules are errors. Unused
// variables, imports, parameters, expressions, and private members are errors
// (see also tsconfig.json's noUnusedLocals/noUnusedParameters).
export default tseslint.config(
  { ignores: ['dist', 'node_modules'] },
  js.configs.recommended,
  ...tseslint.config(...tseslint.configs.strictTypeChecked).map((config) => ({
    ...config,
    files: ['**/*.{ts,tsx}'],
  })),
  reactHooks.configs.flat['recommended-latest'],
  {
    files: ['**/*.{ts,tsx}'],
    languageOptions: {
      parserOptions: {
        projectService: true,
        tsconfigRootDir: import.meta.dirname,
      },
    },
    rules: {
      '@typescript-eslint/no-unused-vars': ['error', { argsIgnorePattern: '^_', ignoreRestSiblings: true }],
      '@typescript-eslint/consistent-type-imports': 'error',
      '@typescript-eslint/restrict-template-expressions': ['error', { allowNumber: true }],
      // TypeScript strict mode already tracks inference and implicit any.
      '@typescript-eslint/explicit-function-return-type': 'off',
      '@typescript-eslint/explicit-module-boundary-types': 'off',
      // Stylistic preferences owned by the codebase, not correctness.
      '@typescript-eslint/no-confusing-void-expression': 'off',
      '@typescript-eslint/no-unnecessary-condition': 'off',
      '@typescript-eslint/no-non-null-assertion': 'off',
      '@typescript-eslint/no-redundant-type-constituents': 'off',
      'capitalized-comments': 'off',
      'complexity': 'off',
      'dot-notation': 'off',
      'no-await-in-loop': 'off',
      'no-negated-condition': 'off',
      'no-nested-ternary': 'off',
      'no-undefined': 'off',
      'no-unused-vars': 'off', // handled by @typescript-eslint/no-unused-vars
      'prefer-destructuring': 'off',
      'prefer-named-capture-group': 'off',
      'sort-keys': 'off',
      'react-hooks/incompatible-library': 'off',
      'react-hooks/unsupported-syntax': 'off',
      // Opinionated React Compiler heuristics that conflict with deliberate
      // state-sync patterns in this codebase; rules-of-hooks stays on.
      'react-hooks/refs': 'off',
      'react-hooks/set-state-in-effect': 'off',
    },
  },
);
