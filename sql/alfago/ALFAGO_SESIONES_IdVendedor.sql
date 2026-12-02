-- Alfa GO: vendedor elegido con POST /api/alfago/v1/login-vendedor.
-- Ejecutar en ALFA_CENTRAL. Se puede ejecutar más de una vez.
-- Si queda en NULL, wsAlfa usa TA_USUARIOS.IDVENDEDOR del usuario de la sesión.
IF COL_LENGTH('dbo.ALFAGO_SESIONES', 'IdVendedor') IS NULL
    ALTER TABLE dbo.ALFAGO_SESIONES ADD IdVendedor nvarchar(50) NULL;
