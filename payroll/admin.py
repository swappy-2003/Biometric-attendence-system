from django.contrib import admin

from .models import EmployeeSalary, PayrollRun, Payslip, SalaryComponent, SalaryStructure, SalaryStructureItem

admin.site.register(SalaryComponent)
admin.site.register(SalaryStructure)
admin.site.register(SalaryStructureItem)
admin.site.register(EmployeeSalary)
admin.site.register(PayrollRun)
admin.site.register(Payslip)
