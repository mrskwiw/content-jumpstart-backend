import { Link } from 'react-router-dom';

/**
 * 404 page rendered for any route that does not exist.
 * Gives the visitor a clear message and a way back instead of a silent redirect.
 */
export default function NotFound() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-neutral-50 dark:bg-neutral-950 p-6">
      <div className="text-center space-y-4">
        <p className="text-5xl font-bold text-neutral-300 dark:text-neutral-600">404</p>
        <h1 className="text-2xl font-semibold text-neutral-900 dark:text-neutral-100">Page not found</h1>
        <p className="text-neutral-600 dark:text-neutral-400">
          The page you are looking for does not exist or has moved.
        </p>
        <Link
          to="/"
          className="inline-block rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700"
        >
          Back to home
        </Link>
      </div>
    </main>
  );
}
