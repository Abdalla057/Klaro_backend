from django.contrib import admin
from .models import PrinterProfile, PrintingSettings, PrintJob, PrintHistory, PrintTemplate

admin.site.register(PrinterProfile)
admin.site.register(PrintingSettings)
admin.site.register(PrintJob)
admin.site.register(PrintHistory)
admin.site.register(PrintTemplate)
