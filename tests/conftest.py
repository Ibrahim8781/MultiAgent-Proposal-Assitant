import asyncio


def pytest_asyncio_loop_factories(config, item):
    # psycopg's async mode needs a selector loop; the Windows default (Proactor) fails.
    return {"selector": asyncio.SelectorEventLoop}
