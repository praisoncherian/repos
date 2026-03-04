import sqlite3
from flask import Flask, render_template, request, jsonify, g
import os

app = Flask(__name__)
DATABASE = 'accounting.db'

def get_db():
    db = getattr(g, '_database', None)
    if db is None:
        db = g._database = sqlite3.connect(DATABASE)
        db.row_factory = sqlite3.Row
    return db

@app.teardown_appcontext
def close_connection(exception):
    db = getattr(g, '_database', None)
    if db is not None:
        db.close()

def init_db():
    with app.app_context():
        db = get_db()
        with open('schema.sql', mode='r') as f:
            db.cursor().executescript(f.read())
        db.commit()

        # Insert defaults if empty
        cursor = db.cursor()
        cursor.execute("SELECT COUNT(*) as count FROM companies")
        if cursor.fetchone()['count'] == 0:
            cursor.execute("INSERT INTO companies (name) VALUES ('Default Company')")
            company_id = cursor.lastrowid
            
            # Default Accounts
            accounts = [
                ('Cash', 'Asset'),
                ('Bank Account', 'Asset'),
                ('Accounts Receivable', 'Asset'),
                ('Equipment', 'Asset'),
                ('Accounts Payable', 'Liability'),
                ('Sales Tax Payable', 'Liability'),
                ('Owner Equity', 'Equity'),
                ('Sales Revenue', 'Revenue'),
                ('Service Revenue', 'Revenue'),
                ('Rent Expense', 'Expense'),
                ('Utilities Expense', 'Expense'),
                ('Office Supplies', 'Expense')
            ]
            for acc in accounts:
                cursor.execute("INSERT INTO accounts (company_id, name, type) VALUES (?, ?, ?)", (company_id, acc[0], acc[1]))
            db.commit()

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/api/companies', methods=['GET', 'POST'])
def manage_companies():
    db = get_db()
    cursor = db.cursor()
    if request.method == 'GET':
        cursor.execute("SELECT * FROM companies")
        companies = [dict(row) for row in cursor.fetchall()]
        return jsonify(companies)
    else:
        data = request.json
        cursor.execute("INSERT INTO companies (name) VALUES (?)", (data['name'],))
        db.commit()
        return jsonify({'id': cursor.lastrowid, 'name': data['name']}), 201

@app.route('/api/accounts', methods=['GET', 'POST'])
def manage_accounts():
    db = get_db()
    cursor = db.cursor()
    company_id = request.args.get('company_id', 1)
    if request.method == 'GET':
        cursor.execute("SELECT * FROM accounts WHERE company_id = ?", (company_id,))
        accounts = [dict(row) for row in cursor.fetchall()]
        return jsonify(accounts)
    else:
        data = request.json
        cursor.execute("INSERT INTO accounts (company_id, name, type, description) VALUES (?, ?, ?, ?)", 
                       (company_id, data['name'], data['type'], data.get('description', '')))
        db.commit()
        return jsonify({'id': cursor.lastrowid}), 201

@app.route('/api/journal_entries', methods=['GET', 'POST'])
def manage_journal_entries():
    db = get_db()
    cursor = db.cursor()
    company_id = request.args.get('company_id', 1)
    if request.method == 'GET':
        cursor.execute("SELECT * FROM journal_entries WHERE company_id = ? ORDER BY entry_date DESC", (company_id,))
        entries = [dict(row) for row in cursor.fetchall()]
        for entry in entries:
            cursor.execute('''
                SELECT l.*, a.name as account_name, a.type as account_type
                FROM journal_entry_lines l
                JOIN accounts a ON l.account_id = a.id
                WHERE l.journal_entry_id = ?
            ''', (entry['id'],))
            entry['lines'] = [dict(row) for row in cursor.fetchall()]
        return jsonify(entries)
    else:
        data = request.json
        # double entry validation
        total_debit = sum([float(l.get('debit', 0) or 0) for l in data.get('lines', [])])
        total_credit = sum([float(l.get('credit', 0) or 0) for l in data.get('lines', [])])
        
        if round(total_debit, 2) != round(total_credit, 2):
            return jsonify({'error': 'Debits and Credits must be equal'}), 400
        
        try:
            cursor.execute("INSERT INTO journal_entries (company_id, entry_date, reference_no, description) VALUES (?, ?, ?, ?)",
                           (company_id, data['entry_date'], data.get('reference_no', ''), data.get('description', '')))
            entry_id = cursor.lastrowid
            
            for line in data.get('lines', []):
                cursor.execute("INSERT INTO journal_entry_lines (journal_entry_id, account_id, project_id, debit, credit) VALUES (?, ?, ?, ?, ?)",
                               (entry_id, line['account_id'], line.get('project_id'), line.get('debit', 0) or 0, line.get('credit', 0) or 0))
            db.commit()
            return jsonify({'id': entry_id}), 201
        except Exception as e:
            db.rollback()
            return jsonify({'error': str(e)}), 500

@app.route('/api/documents', methods=['GET', 'POST'])
def manage_documents():
    db = get_db()
    cursor = db.cursor()
    company_id = request.args.get('company_id', 1)
    if request.method == 'GET':
        cursor.execute("SELECT * FROM documents WHERE company_id = ? ORDER BY created_at DESC", (company_id,))
        return jsonify([dict(row) for row in cursor.fetchall()])
    else:
        data = request.json
        
        # Determine if this is a bulk operation or a single record
        if isinstance(data, list):
            # Bulk processing mode
            inserted_ids = []
            try:
                for doc in data:
                    cursor.execute("INSERT INTO documents (company_id, doc_type, entity_name, amount) VALUES (?, ?, ?, ?)",
                                   (company_id, doc['doc_type'], doc.get('entity_name', ''), doc['amount']))
                    inserted_ids.append(cursor.lastrowid)
                db.commit()
                return jsonify({'message': 'Bulk operation successful', 'ids': inserted_ids}), 201
            except Exception as e:
                db.rollback()
                return jsonify({'error': str(e)}), 500
        else:
            # Single document processing
            cursor.execute("INSERT INTO documents (company_id, doc_type, entity_name, amount) VALUES (?, ?, ?, ?)",
                           (company_id, data['doc_type'], data.get('entity_name', ''), data['amount']))
            db.commit()
            return jsonify({'id': cursor.lastrowid}), 201

# Endpoint to fetch a trial balance report
@app.route('/api/reports/trial_balance')
def trial_balance():
    db = get_db()
    cursor = db.cursor()
    company_id = request.args.get('company_id', 1)
    
    query = '''
    SELECT a.id, a.name, a.type, SUM(l.debit) as total_debit, SUM(l.credit) as total_credit
    FROM accounts a
    LEFT JOIN journal_entry_lines l ON a.id = l.account_id
    LEFT JOIN journal_entries je ON l.journal_entry_id = je.id AND je.company_id = ?
    WHERE a.company_id = ?
    GROUP BY a.id, a.name, a.type
    '''
    cursor.execute(query, (company_id, company_id))
    accounts_data = [dict(row) for row in cursor.fetchall()]
    
    # Process net balance
    trial_balance_list = []
    for acc in accounts_data:
        td = acc['total_debit'] or 0
        tc = acc['total_credit'] or 0
        balance = 0
        balance_type = ''
        
        # Debits increase Assets and Expenses
        if acc['type'] in ['Asset', 'Expense']:
            balance = td - tc
            if balance > 0:
                balance_type = 'Debit'
            elif balance < 0:
                balance_type = 'Credit'
                balance = abs(balance)
        # Credits increase Liabilities, Equity, Revenue
        else:
            balance = tc - td
            if balance > 0:
                balance_type = 'Credit'
            elif balance < 0:
                balance_type = 'Debit'
                balance = abs(balance)
                
        trial_balance_list.append({
            'account_name': acc['name'],
            'account_type': acc['type'],
            'total_debit': td,
            'total_credit': tc,
            'balance': balance,
            'balance_type': balance_type
        })
            
    return jsonify(trial_balance_list)

if __name__ == '__main__':
    if not os.path.exists(DATABASE):
        init_db()
    app.run(debug=True, port=5000)
