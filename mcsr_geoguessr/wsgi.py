from .app import create_app

app = create_app(schedule_dailies=True)
