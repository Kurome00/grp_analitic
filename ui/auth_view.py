"""Окна входа и управления учётными записями приложения."""
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Optional

from core.auth import normalize_username

from .widgets_calc import attach_table_filter
from .window_utils import fit_window

BG = '#eceff1'
CARD = '#ffffff'
TEXT = '#263238'
SUB = '#546e7a'
ACCENT = '#37474f'
ERROR = '#c62828'


def _label(parent, text, row, column=0):
    tk.Label(parent, text=text, font=('Arial', 10), bg=CARD, fg=TEXT,
             anchor=tk.W).grid(row=row, column=column, sticky=tk.W,
                               padx=(0, 8), pady=6)


def _entry(parent, row, column=1, show=None):
    entry = tk.Entry(parent, width=30, font=('Arial', 10), show=show or '')
    entry.grid(row=row, column=column, sticky=tk.W, pady=6)
    return entry


def _button(parent, text, command, row, column):
    return tk.Button(
        parent, text=text, command=command, font=('Arial', 10, 'bold'),
        bg=ACCENT, fg='white', activebackground='#546e7a',
        activeforeground='white', bd=0, relief='flat', padx=16, pady=6,
        cursor='hand2').grid(row=row, column=column, padx=6, pady=6)


class LoginDialog:
    def __init__(self, master, db):
        self.db = db
        self.result: Optional[str] = None
        self.window = tk.Toplevel(master)
        self.window.title('Вход в систему')
        self.window.configure(bg=BG)
        self.window.resizable(False, False)
        self.window.grab_set()
        self.window.protocol('WM_DELETE_WINDOW', self.cancel)
        self.window.bind('<Return>', lambda _event: self.submit())
        self.window.bind('<Escape>', lambda _event: self.cancel())

        frame = tk.Frame(self.window, bg=CARD, padx=24, pady=20)
        frame.pack(fill=tk.BOTH, expand=True, padx=12, pady=12)
        tk.Label(frame, text='Авторизация', font=('Arial', 14, 'bold'),
                 bg=CARD, fg=TEXT).grid(row=0, column=0, columnspan=2,
                                        sticky=tk.W, pady=(0, 12))
        _label(frame, 'Логин:', 1)
        self.name = _entry(frame, 1)
        _label(frame, 'Пароль:', 2)
        self.password = _entry(frame, 2, show='*')

        self.error = tk.StringVar()
        tk.Label(frame, textvariable=self.error, font=('Arial', 9),
                 bg=CARD, fg=ERROR, anchor=tk.W, justify=tk.LEFT,
                 wraplength=320).grid(row=3, column=0, columnspan=2,
                                      sticky=tk.W, pady=(6, 0))

        buttons = tk.Frame(frame, bg=CARD)
        buttons.grid(row=4, column=0, columnspan=2, sticky=tk.E, pady=(14, 0))
        self.submit_btn = tk.Button(
            buttons, text='Войти', command=self.submit,
            font=('Arial', 10, 'bold'), bg=ACCENT, fg='white',
            activebackground='#546e7a', activeforeground='white',
            bd=0, relief='flat', padx=18, pady=6, cursor='hand2')
        self.submit_btn.pack(side=tk.RIGHT, padx=(6, 0))
        self.register_btn = tk.Button(
            buttons, text='Регистрация', command=self.register,
            font=('Arial', 10), bg='#e0e5ea', fg=TEXT,
            activebackground='#cfd8dc', bd=0, relief='flat',
            padx=18, pady=6, cursor='hand2')
        self.register_btn.pack(side=tk.RIGHT, padx=(6, 0))
        tk.Button(buttons, text='Выход', command=self.cancel,
                  font=('Arial', 10), bg='#e0e5ea', fg=TEXT,
                  activebackground='#cfd8dc', bd=0, relief='flat',
                  padx=18, pady=6, cursor='hand2').pack(side=tk.RIGHT)

        self.note = tk.StringVar()
        tk.Label(frame, textvariable=self.note, font=('Arial', 8), bg=CARD,
                 fg=SUB, wraplength=320, justify=tk.LEFT,
                 anchor=tk.W).grid(row=5, column=0, columnspan=2,
                                   sticky=tk.W, pady=(12, 0))
        try:
            has_users = bool(db.list_users())
        except Exception:
            has_users = True
        if not has_users:
            self.note.set('Пользователей нет. Нажмите «Регистрация» и создайте '
                          'первую учётную запись с логином «admin» — она будет '
                          'администратором.')

        fit_window(self.window, master, min_width=420, min_height=300)
        (self.register_btn if not has_users else self.name).focus_set()

    def submit(self):
        name = self.name.get().strip()
        password = self.password.get()
        if not name or not password:
            self.error.set('Введите логин и пароль')
            return
        self.submit_btn.config(state='disabled')
        self.window.update_idletasks()
        try:
            user = self.db.authenticate_user(name, password)
        except Exception as exc:
            self.submit_btn.config(state='normal')
            messagebox.showerror(
                'Ошибка входа', f'Не удалось проверить учётные данные:\n{exc}',
                parent=self.window)
            return
        if user:
            self.result = user
            self.window.destroy()
            return
        self.error.set('Неверный логин или пароль')
        self.password.delete(0, 'end')
        self.submit_btn.config(state='normal')
        self.password.focus_set()

    def register(self):
        self.window.unbind('<Return>')
        self.window.unbind('<Escape>')
        try:
            username = RegistrationDialog.show(self.window, self.db)
        finally:
            self.window.bind('<Return>', lambda _event: self.submit())
            self.window.bind('<Escape>', lambda _event: self.cancel())
        if not username:
            return
        self.name.delete(0, 'end')
        self.name.insert(0, username)
        self.password.delete(0, 'end')
        self.error.set('')
        self.note.set('Регистрация выполнена. Введите пароль и нажмите «Войти».')
        self.password.focus_set()

    def cancel(self):
        self.result = None
        self.window.destroy()

    @classmethod
    def show(cls, master, db) -> Optional[str]:
        dialog = cls(master, db)
        master.wait_window(dialog.window)
        return dialog.result


class RegistrationDialog:
    def __init__(self, master, db):
        self.db = db
        self.result: Optional[str] = None
        self.window = tk.Toplevel(master)
        self.window.title('Регистрация')
        self.window.configure(bg=BG)
        self.window.resizable(False, False)
        self.window.transient(master)
        self.window.grab_set()
        self.window.protocol('WM_DELETE_WINDOW', self.window.destroy)
        self.window.bind('<Return>', lambda _event: self.submit())
        self.window.bind('<Escape>', lambda _event: self.window.destroy())

        frame = tk.Frame(self.window, bg=CARD, padx=24, pady=20)
        frame.pack(fill=tk.BOTH, expand=True, padx=12, pady=12)
        tk.Label(frame, text='Новая учётная запись',
                 font=('Arial', 14, 'bold'), bg=CARD, fg=TEXT).grid(
                     row=0, column=0, columnspan=2, sticky=tk.W,
                     pady=(0, 12))
        _label(frame, 'Логин:', 1)
        self.name = _entry(frame, 1)
        _label(frame, 'Пароль:', 2)
        self.password = _entry(frame, 2, show='*')
        _label(frame, 'Повторите пароль:', 3)
        self.confirm = _entry(frame, 3, show='*')

        self.error = tk.StringVar()
        tk.Label(frame, textvariable=self.error, font=('Arial', 9), bg=CARD,
                 fg=ERROR, anchor=tk.W, justify=tk.LEFT, wraplength=320).grid(
                     row=4, column=0, columnspan=2, sticky=tk.W, pady=(6, 0))
        self.submit_btn = tk.Button(
            frame, text='Зарегистрироваться', command=self.submit,
            font=('Arial', 10, 'bold'), bg=ACCENT, fg='white',
            activebackground='#546e7a', activeforeground='white',
            bd=0, relief='flat', padx=18, pady=6, cursor='hand2')
        self.submit_btn.grid(row=5, column=1, sticky=tk.E, pady=(14, 0))

        fit_window(self.window, master, min_width=420, min_height=320)
        self.name.focus_set()

    def submit(self):
        name = self.name.get().strip()
        password = self.password.get()
        if not name:
            self.error.set('Введите логин')
            return
        if len(password) < 4:
            self.error.set('Пароль должен быть не короче 4 символов')
            return
        if password != self.confirm.get():
            self.error.set('Пароль и подтверждение не совпадают')
            return
        self.submit_btn.config(state='disabled')
        self.window.update_idletasks()
        try:
            added = self.db.add_user(name, password)
        except Exception as exc:
            self.submit_btn.config(state='normal')
            messagebox.showerror(
                'Регистрация', f'Не удалось создать учётную запись:\n{exc}',
                parent=self.window)
            return
        if not added:
            self.error.set('Такой логин уже существует')
            self.submit_btn.config(state='normal')
            return
        self.result = normalize_username(name)
        self.window.destroy()

    @classmethod
    def show(cls, master, db) -> Optional[str]:
        dialog = cls(master, db)
        master.wait_window(dialog.window)
        return dialog.result


class PasswordDialog:
    def __init__(self, master, db, username):
        self.db = db
        self.username = username
        self.done = False
        self.window = tk.Toplevel(master)
        self.window.title('Смена пароля')
        self.window.configure(bg=BG)
        self.window.resizable(False, False)
        self.window.transient(master)
        self.window.grab_set()
        self.window.protocol('WM_DELETE_WINDOW', self.window.destroy)
        self.window.bind('<Return>', lambda _event: self.submit())
        self.window.bind('<Escape>', lambda _event: self.window.destroy())

        frame = tk.Frame(self.window, bg=CARD, padx=24, pady=20)
        frame.pack(fill=tk.BOTH, expand=True, padx=12, pady=12)
        tk.Label(frame, text=f'Пользователь: {username}',
                 font=('Arial', 12, 'bold'), bg=CARD, fg=TEXT).grid(
                     row=0, column=0, columnspan=2, sticky=tk.W, pady=(0, 14))
        _label(frame, 'Текущий пароль:', 1)
        self.current = _entry(frame, 1, show='*')
        _label(frame, 'Новый пароль:', 2)
        self.new = _entry(frame, 2, show='*')
        _label(frame, 'Повторите новый:', 3)
        self.confirm = _entry(frame, 3, show='*')
        _button(frame, 'Сохранить', self.submit, 4, 1)

        fit_window(self.window, master, min_width=400, min_height=300)
        self.current.focus_set()

    def submit(self):
        current = self.current.get()
        new = self.new.get()
        if len(new) < 4:
            messagebox.showwarning('Смена пароля',
                                   'Новый пароль должен быть не короче 4 символов.',
                                   parent=self.window)
            return
        if new != self.confirm.get():
            messagebox.showwarning('Смена пароля',
                                   'Новый пароль и подтверждение не совпадают.',
                                   parent=self.window)
            return
        try:
            if not self.db.authenticate_user(self.username, current):
                messagebox.showerror('Смена пароля',
                                     'Текущий пароль неверен.',
                                     parent=self.window)
                return
            self.db.change_password(self.username, new)
        except Exception as exc:
            messagebox.showerror(
                'Смена пароля', f'Не удалось сохранить пароль:\n{exc}',
                parent=self.window)
            return
        self.done = True
        self.window.destroy()

    @classmethod
    def show(cls, master, db, username) -> bool:
        dialog = cls(master, db, username)
        master.wait_window(dialog.window)
        return dialog.done


class UsersDialog:
    def __init__(self, master, db, current_user):
        self.db = db
        self.current_user = current_user
        self.window = tk.Toplevel(master)
        self.window.title('Пользователи')
        self.window.configure(bg=BG)
        self.window.transient(master)
        self.window.grab_set()
        self.window.protocol('WM_DELETE_WINDOW', self.window.destroy)

        outer = tk.Frame(self.window, bg=BG, padx=12, pady=12)
        outer.pack(fill=tk.BOTH, expand=True)

        filter_row = tk.Frame(outer, bg=BG)
        filter_row.pack(fill=tk.X, pady=(0, 4))
        tk.Label(filter_row, text='Фильтр:', font=('Arial', 9), bg=BG,
                 fg=SUB).pack(side=tk.LEFT, padx=(0, 6))
        search = tk.Entry(filter_row, width=28, font=('Arial', 9))
        search.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.tree = ttk.Treeview(outer, columns=('Логин',), show='headings',
                                 height=8)
        self.tree.heading('Логин', text='Логин')
        self.tree.column('Логин', width=300, minwidth=120)
        self.tree.pack(fill=tk.BOTH, expand=True)
        attach_table_filter(self.tree, search)

        if current_user == 'admin':
            form = tk.LabelFrame(outer, text='Новый пользователь',
                                 font=('Arial', 10, 'bold'), bg=CARD,
                                 fg=TEXT, padx=12, pady=10)
            form.pack(fill=tk.X, pady=(10, 0))
            _label(form, 'Логин:', 0)
            self.name = _entry(form, 0)
            _label(form, 'Пароль:', 1)
            self.password = _entry(form, 1, show='*')
            _button(form, 'Добавить', self.add_user, 2, 1)

        tk.Button(self.window, text='Закрыть', command=self.window.destroy,
                  font=('Arial', 10), bg='#e0e5ea', fg=TEXT, bd=0,
                  relief='flat', padx=18, pady=6,
                  cursor='hand2').pack(pady=(0, 12))

        self.refresh()
        fit_window(self.window, master, min_width=420, min_height=340)

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        for user_id, name in self.db.list_users():
            self.tree.insert('', 'end', iid=str(user_id), values=(name,))

    def add_user(self):
        name = normalize_username(self.name.get())
        password = self.password.get()
        if not name or len(password) < 4:
            messagebox.showwarning('Пользователи',
                                   'Укажите логин и пароль не короче 4 символов.',
                                   parent=self.window)
            return
        try:
            added = self.db.add_user(name, password)
        except Exception as exc:
            messagebox.showerror(
                'Пользователи', f'Не удалось добавить пользователя:\n{exc}',
                parent=self.window)
            return
        if not added:
            messagebox.showerror('Пользователи',
                                 'Такой логин уже существует.',
                                 parent=self.window)
            return
        self.name.delete(0, 'end')
        self.password.delete(0, 'end')
        self.refresh()

    @classmethod
    def show(cls, master, db, current_user):
        dialog = cls(master, db, current_user)
        master.wait_window(dialog.window)
